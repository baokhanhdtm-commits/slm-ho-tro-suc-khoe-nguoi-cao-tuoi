"""Personal profile and the limited evidence prepared for a reviewed assessment."""
from datetime import date
from hashlib import sha256
import hmac
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from data_pipeline.dialogue_controller import normalize
from mobile_app.backend.assessment_context import minimize_external_text


ProfileGroup = Literal["age_group", "gender", "conditions", "medications", "allergies", "notes"]


class HealthProfile(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    display_name: str = Field(default="", max_length=60)
    age: int | None = Field(default=None, ge=0, le=125)
    birth_year: int | None = Field(default=None, ge=1900, le=9999)
    gender: Literal["female", "male", "other"] | None = None
    conditions: str = Field(default="", max_length=600)
    medications: str = Field(default="", max_length=600)
    allergies: str = Field(default="", max_length=400)
    notes: str = Field(default="", max_length=800)
    allowed_groups: set[ProfileGroup] = Field(default_factory=set)

    @model_validator(mode="after")
    def check_age(self):
        if self.age is not None and self.birth_year is not None:
            raise ValueError("Chỉ nhập tuổi hoặc năm sinh.")
        if self.birth_year is not None and not 0 <= date.today().year - self.birth_year <= 125:
            raise ValueError("Năm sinh chưa hợp lệ.")
        return self

    def age_group(self):
        age = date.today().year - self.birth_year if self.birth_year is not None else self.age
        if age is None or age < 60:
            return None
        return "60-69" if age < 70 else "70-79" if age < 80 else "80+"


_RELEVANT = {
    "medications": re.compile(r"\b(thuoc|vien uong|lieu|don thuoc|u[o]?ng thuoc)\b"),
    "allergies": re.compile(r"\b(di ung|noi man|phat ban|ngua|phan ung)\b"),
    "notes": re.compile(r"\b(tien su|benh su|ghi chu|ho so|phau thuat|tung mo)\b"),
}
ACTIVITY_GUIDANCE = (
    "Xác định hoàn cảnh của người đang được hỏi từ bản chép đã xác nhận và lời làm rõ: "
    "resting (đang nghỉ), during_activity (đang vận động), after_activity (vừa vận động xong), "
    "unknown (chưa rõ). Phân biệt thời điểm đo với hoạt động trước đó, đúng chủ thể, phủ định "
    "và lời đính chính mới nhất. Ví dụ 'vừa đi bộ về' là after_activity, "
    "'đang đi bộ' là during_activity, 'đang ngồi nghỉ' là resting. "
    "Mệt, tiếng thở hoặc giá trị BPM riêng lẻ không xác định hoàn cảnh. "
    "Nếu chưa rõ, nêu giới hạn hoặc hỏi một câu khi cần. Dùng hoàn cảnh trong nội dung trả lời, "
    "giữ đúng sáu trường JSON; không thêm trường hoàn cảnh."
)
GENDER_LABELS = {"female": "Nữ", "male": "Nam", "other": "Khác"}


def profile_context(profile, text, excluded, *, external=False, snapshot=None):
    """Project the opted-in fields. A follow-up can reuse only values in its original snapshot."""
    fields = profile.model_dump()
    fields["age_group"] = profile.age_group()
    fields["gender"] = GENDER_LABELS.get(profile.gender)
    words = normalize(text)
    context = {}
    for field in ("age_group", "gender", "conditions", "medications", "allergies", "notes"):
        if field not in profile.allowed_groups or field in excluded:
            continue
        value = fields[field] if snapshot is None else snapshot.get(field)
        if not value or (snapshot is None and field in _RELEVANT and not _RELEVANT[field].search(words)):
            continue
        if snapshot is None and field in ("medications", "allergies", "notes"):
            # Share only on a related turn, and keep a compact extract.
            value = value[:240]
        context[field] = minimize_external_text(value) if external else value
    return context


def review_signature(secret, evidence):
    encoded = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(secret.encode(), encoded, sha256).hexdigest()
