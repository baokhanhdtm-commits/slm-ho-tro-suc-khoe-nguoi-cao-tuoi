"""Recognize narrow, read-only requests for the current assessment's vitals."""
import re
import unicodedata

from data_pipeline.dialogue_controller import normalize
from mobile_app.backend.assessment_context import time_reference


HEART_RATE = "heart_rate_bpm"
SPO2 = "spo2_percent"
_HEART_RATE_WORDS = r"(?:nhip\s+(?:nhip\s+)?tim|mach|bpm)"
_SPO2_WORDS = r"(?:spo\s*(?:2|hai)|do\s+bao\s+hoa\s+(?:oxy|o\s+xy)|nong\s+do\s+(?:oxy|o\s+xy)\s+trong\s+mau)"
_FIELDS = rf"{_HEART_RATE_WORDS}|{_SPO2_WORDS}"
_JOIN = r"(?:va|voi|cung)"
_ACTOR = r"(?:toi|minh|bac|con|chau|ban|app|ung\s+dung)"
_OWNER = r"(?:toi|minh|bac)"
_NUMBER = r"(?:so(?:\s+do)?|chi\s+so)"
_RECENT = r"(?:vua\s+do|vua\s+roi|vua\s+nhan|luc\s+nay|hien\s+tai|cua\s+phien\s+nay|(?:cua\s+)?phien\s+truoc|lan\s+do\s+truoc)"
_MOVEMENT = r"(?:di bo|di tap(?: the duc)?|tap the duc|van dong|chay bo)"
_CONTEXT = re.compile(
    rf"^(?:(?:o|a|uh|da|thi)\s+)*"
    rf"(?:(?:{_ACTOR}\s+)?(?:dang (?:ngoi nghi|nam nghi|nghi ngoi|nghi|{_MOVEMENT})"
    rf"|(?:lat nua moi|chua|vua|chuan bi|sap) {_MOVEMENT}(?: ve| xong)?)(?=\s|$)\s*)*"
)
_REQUEST = re.compile(rf"""
    (?:(?:{_JOIN}|con|nhung|thi)\s+)?
    (?:{_ACTOR}\s+)? (?:(?:hay|co\ the|muon)\s+)?
    (?:(?P<negative>chua\ can|khong\ can|dung|bo\ qua|khong\ muon)\s+)?
    (?:(?P<only>chi)\s+(?:can\s+)?)?
    (?:(?P<verb>doc|xem|gui|hien\ thi|cho\ (?:{_ACTOR}\ )?(?:xem|biet))\s+)?
    (?:giup(?:\s+{_ACTOR})?\s+)? (?:duoc\s+la\s+|la\s+)?
    (?P<target>
        (?:ca\ hai\s+)?(?:{_NUMBER}\s+(?:(?:hien\s+tai|vua\s+do)\s+cua\s+)?)?(?:{_FIELDS})
        (?:\s+{_JOIN}\s+(?:(?:so(?:\ do)?|chi\ so)\s+)?(?:{_FIELDS}))?
        |(?:ca\ hai\ (?:so\ do|chi\ so)|(?:{_NUMBER}|ket\ qua)\s+{_RECENT})
    )
    (?:\s+(?:(?:cua\ )?(?:phien\ nay|lan\ nay)|{_RECENT}|bay\ gio))?
    (?:\s+(?:cua\s+{_OWNER}|{_OWNER}(?=\s+(?:la\s+)?bao\s+nhieu)))?
    (?:\s+(?P<quantity>(?:la\s+)?bao\s+nhieu))?
    (?:\s+(?:cua\s+)?cho\s+{_OWNER}(?:\s+(?:de\s+)?xem)?
       (?=$|\s+(?:duoc\s+khong|thoi|nhe|a)\b))?
    (?:\s+(?P<limit_suffix>thoi))?
    (?:\s+(?:duoc\ khong|voi|nhe|a))*
    (?=\s|$)
""", re.VERBOSE)


def requested_measurements(speech_text: str) -> tuple[str, ...]:
    """Return requested fields only if the whole utterance fits the readout grammar."""
    text = normalize(unicodedata.normalize("NFKC", speech_text))
    remaining = text[_CONTEXT.match(text).end():]
    wanted, excluded, limited = set(), set(), set()
    while remaining:
        clause = _REQUEST.match(remaining)
        if clause is None or not (clause["verb"] or clause["negative"] or clause["quantity"]):
            return ()
        target = clause["target"]
        fields = set()
        if re.search(rf"\b{_HEART_RATE_WORDS}\b", target):
            fields.add(HEART_RATE)
        if re.search(rf"\b{_SPO2_WORDS}\b", target):
            fields.add(SPO2)
        if not fields:
            fields = {HEART_RATE, SPO2}
        if clause["negative"]:
            excluded.update(fields)
        else:
            wanted.update(fields)
            if clause["only"] or clause["limit_suffix"]:
                limited.update(fields)
        remaining = remaining[clause.end():].lstrip()
    if limited and wanted - excluded - limited:
        return ()
    return tuple(field for field in (HEART_RATE, SPO2) if field in wanted - excluded)


def measurement_readout(model_input: dict, *, simulated: bool, bpm_context=None, speech_text=None) -> dict | None:
    text = speech_text if speech_text is not None else model_input["speech_text"]
    fields = requested_measurements(text)
    if time_reference(text) == "session" and (not bpm_context or bpm_context.source != "sensor"):
        return None
    if not fields:
        return None
    source = "mô phỏng " if simulated else ""
    labels = {HEART_RATE: ("Nhịp tim", " nhịp/phút"), SPO2: ("SpO₂", "%")}
    sentences = []
    for field in fields:
        label, unit = labels[field]
        if field == HEART_RATE and bpm_context and bpm_context.source == "sensor":
            measure = bpm_context.selected()
            when = {"current": "hiện tại", "recent": "vừa đo", "session": "của phiên được tham chiếu"}[bpm_context.reference]
            if measure is None:
                sentences.append(f"Chưa có nhịp tim {when} từ MAX30102, bác ạ.")
            else:
                if bpm_context.snapshot_id and measure.sampled_at is not None:
                    when = (f"đo lúc {measure.measured_time}" if bpm_context.reference == "recent"
                            else f"{when}, đo lúc {measure.measured_time},")
                value = measure.display_value if bpm_context.snapshot_id else measure.value
                number = str(value).removesuffix(".0").replace(".", ",")
                sentences.append(f"Nhịp tim {when} từ MAX30102 là {number}{unit} ạ.")
            continue
        if field == SPO2 and bpm_context and bpm_context.oxygen:
            oxygen = bpm_context.oxygen
            measure = oxygen.selected()
            when = {"current": "hiện tại", "recent": "vừa đo", "session": "của phiên được tham chiếu"}[oxygen.reference]
            if measure is None:
                sentences.append(f"Chưa có SpO₂ {when} từ MAX30102, bác ạ.")
            else:
                if oxygen.snapshot_id and measure.sampled_at is not None:
                    when = (f"đo lúc {measure.measured_time}" if oxygen.reference == "recent"
                            else f"{when}, đo lúc {measure.measured_time},")
                value = measure.display_value if oxygen.snapshot_id else measure.value
                number = str(value).removesuffix(".0").replace(".", ",")
                sentences.append(f"SpO₂ ước tính {when} từ MAX30102 là {number}%, bác ạ.")
            continue
        value = model_input[field]
        if value is None:
            sentences.append(f"Phiên này chưa có số đo {label.lower() if field == HEART_RATE else label}, bác ạ.")
        else:
            number = str(value).removesuffix(".0").replace(".", ",")
            sentences.append(f"{label} {source}của phiên này là {number}{unit} ạ.")
    return {
        "response_source": "session_measurements",
        "inference_backend": None,
        "action": "read_measurement",
        "requested_measurements": list(fields),
        "delivered_output": {
            "intent": "request_guidance", "emotion": "unclear", "risk_level": None,
            "risk_reason": "Yêu cầu đọc số đo của phiên hiện tại.",
            "recommendation": " ".join(sentences), "follow_up_question": None,
        },
    }
