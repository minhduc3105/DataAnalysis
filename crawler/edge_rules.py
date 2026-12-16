"""Luật chất lượng cạnh dùng chung: tên chung chung, show ngoài phạm vi, từ khóa theo loại quan hệ, cạnh tin cậy khi tìm đường."""
from __future__ import annotations

import re
import unicodedata

from .common import normalize_name

# Danh xưng đứng một mình không phải một người cụ thể ("nữ ca sĩ", "netizen").
ROLE_NOUNS = {normalize_name(w) for w in (
    "ca sĩ", "nữ ca sĩ", "nam ca sĩ", "nhạc sĩ", "nữ nhạc sĩ", "nam nhạc sĩ", "rapper", "nữ rapper", "nam rapper", "nghệ sĩ", "nữ nghệ sĩ",
    "nam nghệ sĩ", "giọng ca", "nữ giọng ca", "nam giọng ca", "producer", "nhà sản xuất", "netizen", "cư dân mạng", "khán giả", "fan",
    "người hâm mộ", "đàn chị", "đàn em", "đàn anh", "đồng nghiệp", "học trò", "ê-kíp", "ekip", "em xinh", "anh trai", "anh tài", "chị đẹp",
    "chị cả", "nam thần", "nữ thần", "hot girl", "hot boy", "diva", "ban giám khảo", "giám khảo", "huấn luyện viên", "hlv", "thí sinh",
    "ca nương", "thành viên", "trưởng nhóm", "bố", "mẹ", "vợ", "chồng", "bạn gái", "bạn trai", "người yêu", "con gái", "con trai",
)}
# Tiền tố nghề ngoài âm nhạc: "Á hậu Hương Ly" là người khác/ngoài phạm vi, không bỏ tiền tố để nối vào ca sĩ cùng tên.
NON_MUSIC_PREFIX = re.compile(r"^(?:a hau|hoa hau|nguoi mau|sieu mau|dien vien|cau thu|nha bao|doanh nhan|hot girl|hot boy|tiktoker|streamer|youtuber|vlogger)\b")
NAME_NOTE = re.compile(r"\s*[(\[“\"«].*$")

# Show/Event ngoài âm nhạc: thi sắc đẹp/người mẫu (đã chốt ngoài phạm vi), phim, game show giải trí, trò chơi điện tử.
OUT_OF_SCOPE_SHOW = re.compile(
    r"hoa hau|\bmiss\b|top model|nguoi mau|sieu mau|the face|gentleman|quy ong|model kid|\bphim\b|running man|2 ngay 1 dem|cuoi xuyen viet|"
    r"tao quan|bua trua vui ve|me vang nha|bo oi|sao nhap ngu|cuoc dua ky thu|nguoi ay la ai|ai la trieu phu|crossfire|lien quan|game|"
    r"chi muoi ba|sieu lay|sieu lua|gap lai chi bau|nguoi phan xu|ve nha di con|nha ba nu|bao to truong son|haunting|de men|chiem doat|"
    r"chia khoa tram ty|em chao sep|nguoi mot nha|tuong lua|loi the non song|tho oi|nha ba toi|la lam a nha|quan nha haha|go cua tham nha|"
    r"cuoc hen cuoi tuan|troi sinh mot cap|tam dau y hop|vietnam why not|dan ong phai the|noi di ngai gi|buoc nhay hoan vu|mai am gia dinh|"
    r"tro ve giua yeu thuong|guong mat showbiz|showbiz thoi covid|mui vi cua nhung chuyen di|hieu ben tau|4 nam 2 chang|moi tinh dau|"
    r"gap go thanh xuan|sinh tu|top trending|bxh|bang xep hang"
)
# Chữ chung của tên show/sự kiện; bỏ hết mà không còn chữ nào thì không phải tên riêng ("concert cá nhân", "chương trình này").
SHOW_FILLER = {normalize_name(w) for w in (
    "chương trình", "show", "gameshow", "truyền hình", "thực tế", "cuộc thi", "âm nhạc", "concert", "live", "liveshow", "minishow", "showcase",
    "fan", "meeting", "fanmeeting", "đêm", "nhạc", "đêm nhạc", "band", "tour", "gala", "sự kiện", "riêng", "cá nhân", "đầu tiên", "mới", "này",
    "đó", "kia", "lần", "tập", "mùa", "một", "hai", "ba", "vòng", "the", "a", "của", "quốc gia", "quốc tế", "hà nội", "sài gòn", "tp", "hcm",
    "las", "vegas", "day", "kỷ niệm", "năm", "ca hát", "đặc biệt", "lớn", "mv", "livestage", "stage", "studio", "hlv", "huấn luyện viên",
    "giám khảo", "anh", "trai", "chị", "em", "say", "hi", "best", "top", "chinh phục", "đối đầu", "bứt phá", "sinh tử",
)}


def is_role_noun(key: str) -> bool:
    return key in ROLE_NOUNS


def strip_name_note(text: str) -> str:
    """Bỏ phần ghi chú sau tên: "Anh Tú (Tú Voi)" → "Anh Tú", "Anh Tú “Voi Bản Đôn”" → "Anh Tú"."""
    return NAME_NOTE.sub("", text or "").strip()


def show_out_of_scope(key: str) -> bool:
    return bool(OUT_OF_SCOPE_SHOW.search(key))


def has_proper_name(key: str) -> bool:
    tokens = key.split()
    i, rest = 0, []
    while i < len(tokens):
        two = " ".join(tokens[i:i + 2])
        if two in SHOW_FILLER:
            i += 2
            continue
        if tokens[i] not in SHOW_FILLER and not tokens[i].isdigit():
            rest.append(tokens[i])
        i += 1
    return bool(rest)


def _rx(words: str) -> re.Pattern:
    return re.compile(words, re.IGNORECASE)


# (mạnh, yếu, chặn): có từ mạnh là nhận; chỉ có từ yếu thì nhận khi không có từ chặn; không có từ nào thì loại.
# So khớp trên chữ có dấu vì bỏ dấu thì "kiện" trùng "kiến", "hát" trùng "hạt".
CUES: dict[str, tuple[re.Pattern | None, re.Pattern | None, re.Pattern | None]] = {
    "DISPUTED_WITH": (
        _rx(r"(?<!sự )\bkiện\b|khởi kiện|đâm đơn|tố cáo|tranh chấp|(?<!không )mâu thuẫn|(?<!không )bất hòa|(?<!không )bất hoà|(?<!không )xích mích|cạch mặt|không nhìn mặt|"
            r"\bdiss\b|khẩu chiến|đạo nhạc|bản quyền|\bbeef\b|tuyên chiến|cãi vã|to tiếng|kình nhau|đối đầu gay gắt"),
        _rx(r"tranh cãi|chỉ trích|phản bác|đáp trả|\bchê\b|lùm xùm|ồn ào|căng thẳng|mỉa mai|đá xéo|đá đểu|\bkhịa\b|châm ngòi|công kích|phản ứng gắt|"
            r"phản đối|bức xúc|tố khổ|nặng lời|chê bai|chế giễu|đấu khẩu|\btố\b|vướng"),
        _rx(r"hẹn hò|thân thiết|bạn thân|tri kỷ|\bnhầm\b|giống giọng|\bgiống\b|trò chơi|thử thách|\bgame\b|đồng đội|xếp cặp|vượt qua|đánh bại|"
            r"gây tranh cãi|gây tranh luận|dấy lên tranh cãi|cư dân mạng tranh cãi|netizen|nhận xét|khen|chia tay|ủng hộ|đối đầu|không mâu thuẫn|"
            r"quyết chiến|so tài"),
    ),
    "CONTESTANT_ON": (
        _rx(r"thí sinh|dự thi|tham gia thi|tranh tài|quán quân|á quân|giải ba|top \d+|lọt vào|bán kết|chung kết|vòng (?:loại|bứt phá|đối đầu|"
            r"thử giọng|giấu mặt|\d)|bị loại|đi tiếp|ghi danh|casting|anh tài|lộ diện|màn trình diễn tại|đội của|chiến binh|công diễn|nói lời chia tay chương trình"),
        _rx(r"tham gia|góp mặt|xuất hiện|chiến thắng|giành|đoạt|\bthi\b|cuộc thi|trình diễn|sân khấu|mascot"),
        _rx(r"\bhlv\b|huấn luyện viên|giám khảo|cố vấn|dẫn dắt|người dẫn|\bhost\b|khách mời|hỗ trợ|\bphim\b|\bđóng\b|vai diễn|\bvai\b|khán giả|nhận xét"),
    ),
    "JUDGE_ON": (_rx(r"giám khảo"), _rx(r"chấm điểm"), _rx(r"$^")),
    "COACH_ON": (_rx(r"huấn luyện viên|\bhlv\b|\bcoach\b"), _rx(r"dẫn dắt"), _rx(r"$^")),
    "GUEST_ON": (_rx(r"khách mời"), _rx(r"được mời"), _rx(r"$^")),
    "COMPOSED": (
        _rx(r"sáng tác|tác giả|nhạc (?:và|&) lời|chấp bút|songwriter|composer|soạn nhạc|viết nhạc|viết lời|viết ca khúc|viết bài|viết riêng|"
            r"đồng sáng tác|phổ nhạc|phổ thơ"),
        _rx(r"\bviết\b|nhạc sĩ|\blời\b|\bbút\b|đứa con tinh thần|\(|\bcủa\b|chủ nhân|nhạc phẩm|hitmaker"),
        _rx(r"đặt tên|cover|hát lại|làm mới|ca sĩ|giọng ca|đặt hàng|dành tặng|thể hiện|trình bày"),
    ),
    "PRODUCED": (
        _rx(r"producer|sản xuất âm nhạc|phối khí|hòa âm|hoà âm|bản phối|phối lại|\bbeat\b|beatmaker|\bprod\b|music producer|nhà sản xuất âm nhạc|"
            r"mix|master|sản xuất ca khúc|sản xuất bài|sản xuất album|sản xuất ep|sản xuất single"),
        _rx(r"sản xuất|bàn tay|thực hiện|chắp bút|nhào nặn|đứng sau"),
        _rx(r"đạo diễn|\bphim\b|chương trình|music video|\bmv\b|\bquay\b|hình ảnh|ý tưởng|nhà sản xuất phim|biên đạo"),
    ),
    "PERFORMED": (
        _rx(r"\bhát\b|trình bày|thể hiện|song ca|cover|biểu diễn|trình diễn|giọng ca|ca sĩ|ra mắt|phát hành|\bmv\b|single|\brap\b|màn trình diễn|"
            r"comeback|bản hit|\bhit\b|tung|góp giọng|cất giọng|live|sân khấu|ca khúc mới|bài hát mới|album|\bep\b|lên sóng"),
        _rx(r"\S"),
        _rx(r"tiểu thuyết|\btruyện\b|tác giả|đạo diễn|\bnghe\b|yêu thích|review|nhận xét|chấm điểm|\bphim\b|đặt tên|đặt hàng"),
    ),
    "FEATURED_ON": (
        _rx(r"\bft\b|feat|featuring|góp giọng|kết hợp|khách mời|hợp tác|song ca|\bx\b"),
        _rx(r"\bcùng\b|\bvới\b"),
        None,
    ),
    "COLLABORATED_WITH": (
        _rx(r"kết hợp|hợp tác|song ca|collab|featuring|\bft\b|feat|góp giọng|bắt tay|đồng sáng tác|màn kết hợp|\bduet\b|mash-?up|liên khúc|"
            r"cùng (?:nhau )?(?:thực hiện|sáng tác|hát|trình bày|thể hiện|ra mắt|phát hành|biểu diễn|trình diễn|sản xuất|viết|làm nhạc|kết hợp)|"
            r"chung (?:tay|sản phẩm|bài|ca khúc|mv|album|sân khấu)|sản phẩm chung|ca khúc chung|bài hát chung"),
        _rx(r"\bcùng\b|bộ đôi|cặp đôi|bộ ba|\bchung\b|nhóm|trình diễn|trình bày|thể hiện|\bhát\b|thu âm|tái ngộ|tái hợp|ra mắt|tiết mục|\bmv\b|&|"
            r"sân khấu|góp mặt|sự tham gia|làm mới|phiên bản mới|cùng nhau"),
        _rx(r"tôn trọng|\bkhen\b|xếp cặp|\bphim\b|đóng chung|\bđóng\b|\bvai\b|hẹn hò|người yêu|\bvợ\b|\bchồng\b|đám cưới|tình cảm|kiện|mâu thuẫn|"
            r"đối đầu|cùng dự|cùng ngồi|trò chơi|\bgame\b|thử thách|tranh cãi|đánh bại|vượt qua|chuyện tình|diễn xuất|cameo|vocal coach|\bdạy\b|"
            r"học trò|\bfan\b|fan-?boy|thần tượng|ngưỡng mộ|remix lại|\bdiss\b|tấn công|đạo diễn|bên cạnh nhau|đọ sắc|thân với|thân thiết"),
    ),
    "MEMBER_OF": (
        _rx(r"thành viên|trưởng nhóm|nhóm nhạc|ban nhạc|gia nhập|rời nhóm|\bleader\b|giọng ca chính|\bband\b|\("),
        _rx(r"\bnhóm\b|của"),
        _rx(r"diễn viên|đội tuyển"),
    ),
    "PERFORMED_AT": (
        _rx(r"biểu diễn|trình diễn|sân khấu|khách mời|góp mặt|\bhát\b|trình bày|lên sân khấu|line-?up|tiết mục|màn trình diễn|thể hiện|khuấy động|"
            r"\bdiễn\b|performance|mang đến|cháy hết mình"),
        _rx(r"tham gia|xuất hiện|có mặt|đổ bộ"),
        _rx(r"khán giả|\bxem\b|\bphim\b|\bđóng\b|\bvai\b"),
    ),
    "TRACK_OF": (_rx(r"album|\bep\b|nằm trong|tracklist|track|mini album|bài trong|ca khúc trong"), None, None),
    "RELEASED_BY": (_rx(r"phát hành|hãng|label|công ty|trực thuộc|độc quyền|bản quyền|℗|sản xuất bởi|nhà phát hành|record"), None, None),
    "AMBASSADOR_OF": (_rx(r"đại sứ|gương mặt đại diện|quảng cáo|\btvc\b|chiến dịch|nhãn hàng|thương hiệu|hợp tác"), None, None),
    "ORGANIZED_BY": (_rx(r"tổ chức|sản xuất|đơn vị|phát sóng|\bkênh\b|\bđài\b|công ty|nhà sản xuất"), None, None),
}
# Mâu thuẫn trong cặp đã có cạnh hợp tác chỉ giữ khi có từ thật mạnh.
STRONG_DISPUTE = _rx(r"(?<!sự )\bkiện\b|khởi kiện|đâm đơn|tố cáo|\bdiss\b|đạo nhạc|bản quyền|khẩu chiến|cạch mặt|không nhìn mặt|xích mích|bất hòa|bất hoà|\bbeef\b|tuyên chiến")


def _text(sentence: str) -> str:
    return unicodedata.normalize("NFC", sentence or "").casefold()


def cue_check(relation_type: str, sentence: str) -> str:
    """Trả về '' nếu câu có từ khóa hợp với loại quan hệ, ngược lại là lý do loại."""
    strong, weak, block = CUES.get(relation_type, (None, None, None))
    if strong is None and weak is None:
        return ""
    text = _text(sentence)
    if strong is not None and strong.search(text):
        return ""
    if weak is not None and weak.search(text):
        hit = block.search(text) if block is not None else None
        return f"chỉ có từ yếu và có từ chặn '{hit.group(0)}'" if hit else ""
    return f"câu không có từ khóa của {relation_type}"


def strong_dispute(sentence: str) -> bool:
    return bool(STRONG_DISPUTE.search(_text(sentence)))


# Cạnh SLM chỉ từ một bài thuộc các loại dễ sai là mức C: vẫn xem được ở trang thực thể nhưng không dùng tìm đường/SNA.
SOFT_TYPES = ("DISPUTED_WITH", "COLLABORATED_WITH", "CONTESTANT_ON", "JUDGE_ON")
MIN_SOFT_DOCUMENTS = 2


def trusted_edge(var: str = "r") -> str:
    """Điều kiện Cypher cho cạnh mức A/B."""
    soft = ", ".join(f"'{t}'" for t in SOFT_TYPES)
    return f"(NOT coalesce({var}.stage2, false) OR coalesce({var}.roster_verified,false) OR NOT type({var}) IN [{soft}] OR coalesce({var}.n_documents, 0) >= {MIN_SOFT_DOCUMENTS})"
