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
    from .query_understanding import allowed, clauses, local_clause

    parts = clauses(question)
    return bool(parts) and all(allowed(local_clause(part, has_entity)) for part in parts)


def safe_output(value: str) -> bool:
    return not (unsafe(value) or re.search(r"https?://|<[^>]+>|\]\s*\(", value, re.I))
