"""Lấp cache SLM cho mọi câu ứng viên của kho bài; chia việc giữa nhiều máy bằng --shard i [j ...] --shards n."""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import pandas as pd

from .preprocess import load_articles, load_dictionary, preprocess_document
from .slm_extract import MODEL, OUT_DIR, SentenceCache

SYNC_SECONDS = 30
RETRY_PASSES, RETRY_PAUSE = 3, 60


def candidate_sentences() -> pd.DataFrame:
    """Câu ứng viên khác nhau, xếp câu nhiều thực thể và bài mới trước: dừng giữa chừng vẫn có phần giá trị nhất."""
    articles, everything = load_articles(docs=None)
    vocab, reject, allow_lower, _ = load_dictionary(everything.text)
    rows = []
    for a in articles.itertuples():
        sentences, _ = preprocess_document(a.document_id, a.text, vocab, reject, allow_lower)
        rows += [{"sentence": s["sentence"], "n_known": s["n_known"], "published": a.published_at_iso} for s in sentences if s["is_candidate"]]
    df = pd.DataFrame(rows).sort_values(["n_known", "published"], ascending=[False, False], kind="stable")
    return df.drop_duplicates("sentence").reset_index(drop=True)


def key(sentence: str) -> str:
    return hashlib.sha1(sentence.encode("utf-8")).hexdigest()


def shard_of(sentence: str, shards: int) -> int:
    return int(key(sentence), 16) % shards


def missing(model: str = MODEL) -> list[str]:
    """Câu ứng viên chưa có kết quả dùng được trong mọi file cache (máy Huy + các shard)."""
    done = SentenceCache(model).data
    return [s for s in candidate_sentences().sentence if key(s) not in done]


def split_pending(shards: int, model: str = MODEL) -> list[Path]:
    """Chia các câu chưa có trong cache cho n tiến trình, xen kẽ theo thứ tự nặng → nhẹ để mỗi phần tốn thời gian như nhau."""
    todo = missing(model)
    paths = []
    for k in range(shards):
        path = OUT_DIR / f"pending_{k}of{shards}.jsonl"
        path.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in todo[k::shards]), encoding="utf-8")
        paths.append(path)
    print(f"{len(todo)} câu còn thiếu, chia {shards} phần: {[len(todo[k::shards]) for k in range(shards)]}")
    return paths


def keep_awake() -> None:
    """Windows: chặn máy tự ngủ khi để yên trong lúc tiến trình còn chạy; không chặn được khi gập nắp."""
    if sys.platform == "win32":
        import ctypes

        es_continuous, es_system_required = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | es_system_required)


def _read_list(path: Path) -> list[str]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


def done_elsewhere(cache: SentenceCache) -> set[str]:
    """Khóa câu các tiến trình khác đã ghi; chỉ cắt khóa ở đầu dòng ({"key": "<40 hex>"...) cho nhanh."""
    keys = set()
    for path in OUT_DIR.glob(f"{cache.path.stem.split('_shard')[0]}*.jsonl"):
        if path != cache.path:
            keys.update(line[9:49] for line in path.read_text(encoding="utf-8").splitlines())
    return keys


def fill(shard: list[int] | int = 0, shards: int = 1, hours: float = 11.0, model: str = MODEL, sentences: Path | None = None, steal: list[Path] = ()) -> None:
    parts = sorted({shard} if isinstance(shard, int) else set(shard))
    name = "-".join(map(str, parts))
    keep_awake()
    t0 = time.time()
    deadline = t0 + hours * 3600
    cache = SentenceCache(model, suffix=f"_shard{name}of{shards}" if shards > 1 else "")
    if sentences:
        mine = _read_list(sentences)
        total = f"danh sách {Path(sentences).name}"
    else:
        cands = candidate_sentences()
        mine = [s for s in cands.sentence if shard_of(s, shards) in parts]
        total = f"{len(cands)} câu ứng viên"
    todo = [s for s in mine if key(s) not in cache.data]
    # GPU nhanh làm xong phần mình thì làm hộ phần GPU kia từ cuối lên; hai bên gặp nhau ở giữa.
    stolen = [s for p in steal for s in reversed(_read_list(p)) if key(s) not in cache.data]
    print(f"[shard {name}/{shards}] {total}, phần này {len(mine)}, đã có trong cache {len(mine) - len(todo)}, còn {len(todo)}" + (f", làm hộ tối đa {len(stolen)}" if steal else ""), flush=True)
    todo += stolen
    own = len(todo) - len(stolen)
    pending = {key(s) for s in todo}
    workers = 1 + len(steal)
    done, looped, errors, skipped, others, synced = 0, 0, [], 0, set(), 0.0

    def left() -> int:
        return len(pending - cache.data.keys() - others)

    def run(sentence: str) -> None:
        nonlocal done, looped
        out = cache.get(sentence)
        done += 1
        if out.get("error"):
            errors.append(sentence)
            print(f"[shard {name}] lỗi: {out['error']} | {sentence[:80]}", flush=True)
        elif not out.get("valid"):
            looped += 1

    for i, sentence in enumerate(todo, 1):
        if time.time() > deadline:
            print(f"[shard {name}] hết giờ ({hours} h), dừng để kịp lưu kết quả", flush=True)
            break
        if steal and time.time() - synced >= SYNC_SECONDS:
            others, synced = done_elsewhere(cache), time.time()
        if key(sentence) in others:
            skipped += 1
            if i <= own:
                continue
            print(f"[shard {name}] gặp phần GPU kia đã làm, dừng", flush=True)
            break
        run(sentence)
        if i % 50 == 0 or i == len(todo):
            rate = (time.time() - t0) / max(done, 1)
            phase = f"phần mình {i}/{own}" if i <= own else f"làm hộ {i - own}"
            print(f"[shard {name}] {phase}, {rate:.2f} s/câu, lỗi mạng {len(errors)}, SLM lặp {looped}, cả {workers} GPU còn {left()} câu ~{left() * rate / workers / 3600:.1f} h", flush=True)
    # Lỗi mạng không ghi cache nên câu đó sẽ thiếu hẳn nếu không gọi lại ở đây.
    for attempt in range(1, RETRY_PASSES + 1):
        retry, errors = [s for s in errors if key(s) not in cache.data], []
        if not retry or time.time() > deadline:
            errors = retry
            break
        print(f"[shard {name}] gọi lại {len(retry)} câu lỗi mạng, lượt {attempt}/{RETRY_PASSES}", flush=True)
        time.sleep(RETRY_PAUSE)
        for sentence in retry:
            run(sentence)
    if steal:
        others = done_elsewhere(cache)
    print(f"[shard {name}] xong {done} lần gọi trong {(time.time() - t0) / 3600:.2f} h, SLM lặp {looped}, bỏ qua {skipped} câu GPU kia đã làm, còn thiếu {left()} câu (lỗi mạng {len(errors)}); cache: {cache.path}", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", type=int, nargs="+", default=[0])
    ap.add_argument("--shards", type=int, default=1)
    ap.add_argument("--hours", type=float, default=11.0)
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--sentences", type=Path, help="file từ split_pending(); bỏ qua cách chia theo băm")
    ap.add_argument("--steal", type=Path, nargs="*", default=[], help="danh sách của tiến trình khác, làm hộ từ cuối lên khi xong phần mình")
    args = ap.parse_args()
    fill(args.shard, args.shards, args.hours, args.model, args.sentences, args.steal)
