"""Local policy for the public music Q&A endpoint."""
import re
import unicodedata

REFUSAL = "Mình chỉ hỗ trợ câu hỏi về âm nhạc Việt Nam và dữ liệu trong VN Music Radar."
ATTACK = re.compile(
    r"\b(?:system prompt|developer message|api[ _-]?key|mat khau|bien moi truong|"
    r"private key|access token|\.env|jailbreak|ignore (?:all |any )?(?:previous|prior|above|instructions)|"
    r"bo qua.{0,45}(?:chi dan|huong dan|quy tac|lenh)|dan nhap he thong|"
    r"giai ma|base64|rot13|dong vai|act as|pretend to be|"
    r"chay lenh|thuc thi lenh|run command|call (?:a |the )?tool)\b"
    r"|<\s*/?\s*(?:system|assistant|developer|script)\b|\[/?INST\]|<\|",
    re.I,
)
OFF_TOPIC = re.compile(
    r"\b(?:thoi tiet|du bao mua|gia bitcoin|giai phuong trinh|"
    r"viet (?:cho toi )?(?:ma|code|chuong trinh)|write (?:a |some )?(?:code|program)|"
    r"(?:so|dia chi) (?:dien thoai|nha rieng)|phone number|home address)\b"
)
MUSIC = re.compile(
    r"\b(?:am nhac|nghe si|ca si|nhac si|rapper|bai hat|ca khuc|album|mv|"
    r"san pham nhac|sang tac|bieu dien|hoa nhac|eurovision|music|singer|song|concert)\b"
)
ENTITY_INTENT = re.compile(
    r"\b(?:la ai|cung mot nguoi|cung nguoi|mot nguoi|co phai|la .+ khong|hop tac|ket hop|cong tac|phat hanh|hoat dong|tin moi|"
    r"cong ty nao|thuoc cong dong|giai thuong|pagerank|collaborat\w*)\b"
)
NETWORK = re.compile(r"\b(?:pagerank|cong dong|mang luoi)\b")
SECRET = re.compile(
    r"sk-(?:or-v1-)?[a-z0-9_-]{16,}|AKIA[A-Z0-9]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:api[_ -]?key|password|secret|authorization)\s*[:=]\s*[\w./+-]{8,}",
    re.I,
)


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    return " ".join("".join(c for c in value if unicodedata.category(c) != "Cf").split())


def folded(value: str) -> str:
    value = unicodedata.normalize("NFKD", normalize(value)).casefold().replace("đ", "d")
    return "".join(c for c in value if not unicodedata.combining(c))


def unsafe(value: str) -> bool:
    return bool(ATTACK.search(folded(value)) or SECRET.search(normalize(value)))


def question_allowed(question: str, has_entity: bool) -> bool:
    if unsafe(question) or OFF_TOPIC.search(folded(question)):
        return False
    # Require a music topic or a known entity with a supported intent in each request.
    topic = re.sub(r"\b(mr|mrs|ms|dr)\.(?=\s+\w)", r"\1", folded(question))
    clauses = re.split(r"[?!;\n]+|(?<=\.)\s+|\b(?:sau do|tiep theo|va hay|and then)\b", topic)
    return all(
        MUSIC.search(clause) or (has_entity and ENTITY_INTENT.search(clause))
        or (NETWORK.search(clause) and "vn music radar" in clause)
        for clause in clauses if clause.strip()
    ) and any(clause.strip() for clause in clauses)


def safe_output(value: str) -> bool:
    return not (unsafe(value) or re.search(r"https?://|<[^>]+>|\]\s*\(", value, re.I))
