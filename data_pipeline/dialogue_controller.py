"""Bounded dialogue and explicit fallback responses; raw model output stays untouched.

This module controls interaction, not clinical diagnosis or threshold assignment.
An upstream urgent action must come from an independently established decision.
"""
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
import json
import re
import unicodedata
from difflib import SequenceMatcher

from data_pipeline.local_backend import check_output, make_messages, output_action
from data_pipeline.policy.contract import validate_input, validate_target

CONTROLLER_VERSION = 'T4-06-controller-v3-20261126'
MEASUREMENT_NUMBER = r'\d+(?:[.,]\d+)?'
MEASUREMENT_VALUE = rf'{MEASUREMENT_NUMBER}(?:\s*(?:[-–—]|đến|tới|và|hoặc)\s*{MEASUREMENT_NUMBER})?'
MEASUREMENT_LINK = (
    r'(?:\s+(?:của\s+(?:bác|tôi|ông|bà)|đo\s+được|hiện\s+tại|lên\s+tới|giảm\s+còn|'
    r'ở\s+mức|kết\s+quả|giá\s+trị|xấp\s+xỉ|hiển\s+thị|đang|hiện|báo|là|bằng|'
    r'khoảng|tầm|từ|trên|dưới|còn|vượt))*'
    r'\s*[:=<>≤≥]?\s*'
)
MEASUREMENT_BOUNDARY = r'(?!\w|[.,]\d|\s+(?:tuổi|giờ|ngày|tháng|năm)\b)'
MEASUREMENT_TIME = r'(?:\s+đo\s+lúc\s+\d{1,2}:\d{2}(?::\d{2})?)?'
HEART_RATE_NAME = r'\b(?:nhịp\s+tim|mạch|tim\s+đập|hr|heart[ _-]rate(?:_bpm)?)\b'
OXYGEN_NAME = r'\b(?:spo\s*2(?:\s+ước\s+tính)?(?:_percent)?|(?:độ\s+bão\s+hòa\s+)?(?:oxy|ô\s*xy|ô-xy|oxygen)|độ\s+bão\s+hòa)\b'
MEASUREMENT_PATTERNS = {
    'heart_rate_bpm': re.compile(
        rf'{HEART_RATE_NAME}{MEASUREMENT_TIME}{MEASUREMENT_LINK}'
        rf'(?P<labelled>{MEASUREMENT_VALUE}){MEASUREMENT_BOUNDARY}|'
        rf'(?<![\w.,])(?P<unit>{MEASUREMENT_VALUE})\s*'
        r'(?:bpm|nhịp\s*(?:/|mỗi)\s*phút)\b'
    ),
    'spo2_percent': re.compile(
        rf'{OXYGEN_NAME}(?:\s+(?:vừa\s+đo|vừa\s+rồi|trước\s+đó|lúc\s+nãy|của\s+phiên\s+trước))*'
        rf'{MEASUREMENT_TIME}{MEASUREMENT_LINK}(?P<labelled>{MEASUREMENT_VALUE}){MEASUREMENT_BOUNDARY}|'
        rf'(?<![\w.,])(?P<unit>{MEASUREMENT_VALUE})\s*%\s*(?:spo\s*2|oxy|ô\s*xy|ô-xy)\b|'
        rf'\b(?:chỉ\s+số|kết\s+quả\s+đo|số\s+đo)\b{MEASUREMENT_LINK}'
        rf'(?P<percentage>{MEASUREMENT_VALUE})\s*(?:%|phần\s+trăm\b)'
    ),
}
MEASUREMENT_QUESTION = {
    'heart_rate_bpm': re.compile(HEART_RATE_NAME),
    'spo2_percent': re.compile(OXYGEN_NAME),
}
MEASUREMENT_SHORT_REPLY = {
    'heart_rate_bpm': re.compile(rf'({MEASUREMENT_NUMBER})(?:\s*(bpm|(?:nhịp|lần)\s*(?:/|mỗi)\s*phút))?[.!]?'),
    'spo2_percent': re.compile(rf'({MEASUREMENT_NUMBER})(?:\s*(%|phần\s+trăm))?[.!]?'),
}

_SNAPSHOT_METRICS = {
    'heart_rate_bpm': r'\b(?:nhip tim|mach|hr|bpm)\b',
    'spo2_percent': r'\b(?:spo\s*2|do bao hoa oxy)\b',
}
_SNAPSHOT_METRIC = r'(?:nhip tim|mach|hr|bpm|spo\s*2(?: uoc tinh)?|do bao hoa oxy)'
_SNAPSHOT_GENERIC = r'(?:so do|chi so|du lieu cam bien)(?: (?:hien tai|truc tiep|moi|nao))?'
_SNAPSHOT_SUBJECT = (
    rf'(?:(?:{_SNAPSHOT_GENERIC}(?: ve| cua)? )?'
    rf'{_SNAPSHOT_METRIC}(?: (?:va |hoac )?{_SNAPSHOT_METRIC})?|{_SNAPSHOT_GENERIC})'
)
_MEASUREMENT_ABSENT = r'(?:(?:chua|khong) (?:co|nhan duoc|ghi nhan(?: duoc)?|do duoc)|thieu)'
_SNAPSHOT_DENIAL = re.compile(
    rf'\b(?:{_MEASUREMENT_ABSENT} (?:(?:bat ky|ca hai|hai|cac) )?(?P<after>{_SNAPSHOT_SUBJECT})'
    rf'|(?P<before>{_SNAPSHOT_SUBJECT})(?: (?:deu|nay|hien tai|truc tiep))* {_MEASUREMENT_ABSENT})\b',
)
_WRONG_PREVIOUS_SESSION = re.compile(
    rf'\b(?P<subject>{_SNAPSHOT_SUBJECT})(?: nay)?'
    r'(?: (?:duoc xac nhan|duoc do|da do|ghi nhan|duoc lay|la|thuoc))?'
    r'(?: (?:cua|tu|o|trong))? (?:phien truoc|lan do truoc|lan nhan dinh truoc)\b'
)


def snapshot_subject_matches(subject, metrics):
    mentioned = {metric for metric, label in _SNAPSHOT_METRICS.items() if re.search(label, subject)}
    return bool(metrics) and (not mentioned or bool(mentioned.intersection(metrics)))


def denies_confirmed_measurement(clause, confirmed_metrics):
    words = normalize(unicodedata.normalize('NFKC', clause))
    for match in _SNAPSHOT_DENIAL.finditer(words):
        if ('truc tiep' in match[0] or words[match.end():].startswith(' truc tiep')
                or words[:match.start()].endswith('neu ')):
            continue
        if snapshot_subject_matches(match['after'] or match['before'], confirmed_metrics):
            return True
    return False


def confirmed_measurement_errors(response, confirmed):
    """Check absence and session claims about confirmed measurements."""
    captured = {field for field, reading in confirmed.items() if reading['reference'] == 'captured_for_turn'}
    errors = []
    for field in ('risk_reason', 'recommendation', 'follow_up_question'):
        text = response.get(field)
        if not isinstance(text, str):
            continue
        clauses = re.split(r'[;!?]|(?<!\d)[.,]|[.,](?!\d)', text)
        if any(denies_confirmed_measurement(clause, confirmed) for clause in clauses):
            errors.append(f'{field}: denies a confirmed measurement')
        if captured and field != 'follow_up_question':
            words = normalize(unicodedata.normalize('NFKC', text))
            if any(snapshot_subject_matches(match['subject'], captured) for match in _WRONG_PREVIOUS_SESSION.finditer(words)):
                errors.append(f'{field}: describes a measurement from this turn as a previous session')
    return errors


def measurement_mentions(text, pattern):
    normalized = unicodedata.normalize('NFKC', text).casefold()
    return {
        Decimal(value.replace(',', '.'))
        for match in pattern.finditer(normalized)
        for value in re.findall(MEASUREMENT_NUMBER, next(value for value in match.groups() if value))
    }


def verify_factual_consistency(initial_input, user_texts, response, asked_questions=(), *, historical_bpm=None, historical_spo2=None):
    """Check explicitly labelled numeric claims by measure against user evidence."""
    errors = []
    for measurement, pattern in MEASUREMENT_PATTERNS.items():
        known = set()
        snapshot = initial_input[measurement]
        if snapshot is not None:
            known.add(Decimal(str(snapshot)))
        for text in user_texts:
            known.update(measurement_mentions(text, pattern))
        for question, reply in zip(asked_questions, user_texts[1:]):
            question = unicodedata.normalize('NFKC', question).casefold()
            mentioned = [name for name, term in MEASUREMENT_QUESTION.items() if term.search(question)]
            if measurement in mentioned:
                short_value = MEASUREMENT_SHORT_REPLY[measurement].fullmatch(
                    unicodedata.normalize('NFKC', reply).strip().casefold()
                )
                if short_value and (len(mentioned) == 1 or short_value[2]):
                    known.add(Decimal(short_value[1].replace(',', '.')))
        for field in ('risk_reason', 'recommendation', 'follow_up_question'):
            text = response.get(field)
            if isinstance(text, str):
                eligible = known
                prior = historical_bpm if measurement == 'heart_rate_bpm' else historical_spo2
                if prior is not None:
                    historical = Decimal(str(prior))
                    eligible = known | {historical}
                    if historical != (Decimal(str(snapshot)) if snapshot is not None else None):
                        for clause in re.split(r'[;!?]|(?<!\d)[.,]|[.,](?!\d)', text):
                            mentions = measurement_mentions(clause, pattern)
                            words = normalize(clause)
                            if historical in mentions and (re.search(r'\b(?:hien tai|bay gio)\b', words) or not re.search(
                                    r'\b(?:vua do|vua roi|truoc do|phien (?:nay|truoc)|luc do|do luc \d{1,2} \d{2})\b', words)):
                                label = 'heart rate' if measurement == 'heart_rate_bpm' else 'SpO2'
                                errors.append(f'{field}: historical {label} requires explicit time context')
                                break
                unsupported = sorted(measurement_mentions(text, pattern) - eligible)
                if unsupported:
                    values = ', '.join(str(value) for value in unsupported)
                    errors.append(f'{field}: unsupported {measurement} value(s): {values}')
    return errors


def normalize(text):
    text = unicodedata.normalize('NFD', str(text).lower()).replace('đ', 'd')
    text = ''.join(c for c in text if unicodedata.category(c) != 'Mn')
    return ' '.join(re.findall(r'[a-z0-9]+', text))


def repeated_question(question, earlier):
    q = normalize(question)
    return any(q == normalize(old) or
               (len(q) >= 30 and SequenceMatcher(None, q, normalize(old)).ratio() >= .88)
               for old in earlier)


def output_quality(target):
    """Finite, auditable surface checks; not a claim of semantic/medical validity."""
    if not isinstance(target, dict):
        return []
    errors = []
    for key in ('risk_reason', 'recommendation', 'follow_up_question'):
        text = target.get(key)
        if not isinstance(text, str):
            continue
        if (not any(char.isalpha() for char in text)
                or normalize(text) in ('null', 'none', 'n a', 'na')
                or text.strip() in ('无', '無')):
            errors.append(f'{key}: placeholder instead of meaningful text/null')
    q = target.get('follow_up_question')
    if isinstance(q, str):
        if len(q) > 350 or q.count('?') > 2:
            errors.append('question is too long or contains too many separate questions')
        words = normalize(q).split()
        chunks = [tuple(words[i:i+8]) for i in range(max(0, len(words)-7))]
        if chunks and len(chunks)-len(set(chunks)) >= 3:
            errors.append('repeated phrases inside follow_up_question')
    # A sentence in English may use plain Latin letters; do not label it Vietnamese.
    for key in ('risk_reason', 'recommendation', 'follow_up_question'):
        text = target.get(key)
        if isinstance(text, str) and re.search(r'\b(?:please|you should|you have|contact your|do you|are you|no symptoms)\b', text, re.I):
            errors.append(f'{key}: English response requires language review')
    return errors


def cannot_continue(text):
    s = normalize(text)
    return bool(re.search(r'khong the (kiem tra|xac nhan|lam ro)|chuyen (toi|bac) sang|can nguoi (ho tro|giup) truc tiep', s))


def already_answered(question, user_texts):
    """Only explicit facts; a missing symptom report never means symptom absence."""
    q=normalize(question)
    if any(word in q for word in ('trieu chung','bieu hien','dau hieu','hoi hop','kho tho')):
        for text in reversed(user_texts):
            s=normalize(text)
            if any(word in s for word in ('trieu chung','bieu hien','dau hieu','hoi hop','kho tho','dau nguc')):
                return bool(re.search(r'khong (?:co|thay) (?:trieu chung|bieu hien|dau hieu)(?: nao| gi)? (?:dang xay ra|bat thuong|moi)|khong (?:co|thay) (?:trieu chung|bieu hien|dau hieu) (?:nao|gi)$|khong thay dau hieu bat thuong nao',s))
    if re.search(r'do.*(?:nghi|ngoi yen|van dong)',q) and not re.search(r'bao lau|may phut|may gio',q):
        return any(re.search(r'(?:do khi nghi|do luc nghi|ngoi nghi roi do|ngoi yen roi.{0,15}do|ngoi yen trong suot phien)',normalize(t)) for t in user_texts)
    return False


def recommendation_action(text):
    """Route a direct immediate instruction, without assigning a clinical label.

    Conditional safety-net advice is not an instruction to escalate the current
    episode. These narrow language patterns do not infer urgency from symptoms.
    """
    first=re.split(r'[.!?;\n]',str(text),maxsplit=1)[0]
    s=normalize(first)
    if re.search(r'\b(?:neu|khi|trong truong hop)\b',s):return None
    if not re.search(r'\b(?:ngay|ngay lap tuc|khong cho)\b',s):return None
    if 'cap cuu' in s:return 'emergency_now'
    if 'lien he' in s and re.search(r'y te|bac si',s):return 'urgent_contact'
    return None


def _strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key: ' + key)
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('non-finite JSON: ' + value)))


@dataclass
class DialogueController:
    initial_input: dict
    max_clarifications: int = 2
    trusted_action: str | None = None
    generated_history: list = field(default_factory=list)
    asked_questions: list = field(default_factory=list)
    closed: bool = False
    can_clarify: bool = True
    latched_urgent_action: str | None = None
    latched_urgent_risk: str | None = None
    pending_question: bool = False

    def __post_init__(self):
        errors = validate_input(self.initial_input)
        if errors:
            raise ValueError('; '.join(errors))
        if self.max_clarifications != 2:
            raise ValueError('Current project protocol uses two clarification rounds')
        if self.trusted_action not in (None, 'urgent_contact', 'emergency_now'):
            raise ValueError('Unknown trusted action')
        self.initial_input = deepcopy(self.initial_input)
        self.can_clarify = not cannot_continue(self.initial_input['speech_text'])
        self.latched_urgent_action = self.trusted_action

    def request_messages(self):
        if self.closed:
            raise ValueError('Dialogue is closed; start a new interaction rather than asking again')
        if self.pending_question:
            raise ValueError('Wait for the answer to the question already delivered')
        if not self.can_clarify:
            raise ValueError('Clarification is unavailable; use the preflight handoff')
        return make_messages(self.initial_input) + deepcopy(self.generated_history)

    def accept_user_reply(self, text):
        if self.closed or not self.pending_question:
            raise ValueError('No outstanding question in an open dialogue')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('Reply must be nonempty text')
        self.generated_history.append({'role': 'user', 'content': text.strip()})
        self.pending_question = False
        self.can_clarify = self.can_clarify and not cannot_continue(text)

    def preflight(self):
        if self.closed:
            return None
        if self.latched_urgent_action:
            return self._fallback('upstream_urgent_action', [], None, None)
        if not self.can_clarify:
            return self._fallback('clarification_unavailable', [], None, None)
        return None

    def _fallback(self, reason, errors, raw, checked):
        action = self.latched_urgent_action or 'handoff_unresolved'
        risk = self.latched_urgent_risk
        if action == 'emergency_now':
            basis = 'Tình huống đã được chuyển sang ưu tiên hỗ trợ cấp cứu; không tiếp tục hỏi thêm.'
            recommendation = 'Bác tìm hỗ trợ cấp cứu tại nơi mình đang ở ngay. Nếu có thể, nhờ người ở gần giúp liên hệ; không chờ trả lời thêm hoặc đủ số đo.'
        elif action == 'urgent_contact':
            basis = 'Tình huống đã được chuyển sang ưu tiên liên hệ y tế ngay; không chờ làm rõ thêm.'
            recommendation = 'Bác liên hệ nhân viên y tế ngay để được hỗ trợ trực tiếp. Không chờ hệ thống hỏi thêm hoặc đủ số đo.'
        else:
            basis = 'Con chưa thể đưa ra nhận định phù hợp từ thông tin hiện có.'
            recommendation = 'Bác liên hệ nhân viên y tế hoặc người hỗ trợ để trao đổi trực tiếp. Nếu đang có biểu hiện nặng hoặc tăng nhanh, bác tìm trợ giúp khẩn thay vì chờ hệ thống.'
        delivered = {'intent': 'request_guidance', 'emotion': 'unclear', 'risk_level': risk,
                     'risk_reason': basis, 'recommendation': recommendation, 'follow_up_question': None}
        assert not validate_target(delivered, action)
        self.closed = True
        self.pending_question = False
        return {'controller_version': CONTROLLER_VERSION, 'response_source': 'controller_fallback',
                'raw_model_output': raw, 'model_check': checked, 'delivered_output': delivered,
                'action': action, 'stop_reason': reason, 'quality_errors': errors,
                'closed': True, 'model_output_accepted': False,
                'clarifications_asked': len(self.asked_questions)}

    def handle(self, result=None, transport_error=None, *, historical_bpm=None, historical_spo2=None,
               confirmed_measurements=None):
        if self.closed:
            raise ValueError('Dialogue already closed')
        if self.pending_question:
            raise ValueError('A reply is required before another model output')
        if transport_error is not None:
            return self._fallback('transport_error', [str(transport_error)], None, None)
        if not isinstance(result, dict) or not isinstance(result.get('raw'), str):
            return self._fallback('missing_model_output', ['No text output'], None, None)
        raw = result['raw']
        checked = check_output(raw, len(self.asked_questions))
        target = checked['target']
        if result.get('ollama_stats', {}).get('done_reason') == 'length':
            return self._fallback('output_truncated', ['Token limit reached'], raw, checked)
        try:
            _strict_json(raw)
        except (ValueError, TypeError) as exc:
            return self._fallback('invalid_json', [str(exc)], raw, checked)
        users = [self.initial_input['speech_text']] + [
            message['content'] for message in self.generated_history if message['role'] == 'user'
        ]
        if isinstance(target, dict):
            measurement_errors = verify_factual_consistency(
                self.initial_input, users, target, self.asked_questions, historical_bpm=historical_bpm, historical_spo2=historical_spo2
            )
            if measurement_errors:
                return self._fallback('unsupported_measurement', measurement_errors, raw, checked)
        # Keep an urgent label even if another output field is broken. It cannot
        # downgrade a previously established urgent action to an unresolved handoff.
        if isinstance(target, dict):
            risk = target.get('risk_level')
            if risk == 'CRITICAL':
                self.latched_urgent_action = 'emergency_now'
                self.latched_urgent_risk = 'CRITICAL'
            elif risk == 'HIGH' and self.latched_urgent_action != 'emergency_now':
                self.latched_urgent_action = 'urgent_contact'
                self.latched_urgent_risk = 'HIGH'
            elif risk is None and not self.latched_urgent_action:
                self.latched_urgent_action = recommendation_action(target.get('recommendation',''))
            if confirmed_measurements:
                errors = confirmed_measurement_errors(target, confirmed_measurements)
                if errors:
                    return self._fallback('confirmed_measurement_conflict', errors, raw, checked)
        if checked['language_script_check']['flagged']:
            return self._fallback('language_requires_review', ['Han script in user-facing fields'], raw, checked)
        errors = list(checked['errors']) + output_quality(target)
        if errors:
            return self._fallback('invalid_output_contract_or_quality', errors, raw, checked)
        if not self.can_clarify:
            return self._fallback('clarification_unavailable', [], raw, checked)
        q = target['follow_up_question']
        if q and self.latched_urgent_action:
            return self._fallback('urgent_action_must_not_wait', [], raw, checked)
        if q and repeated_question(q, self.asked_questions):
            return self._fallback('repeated_question', [], raw, checked)
        if q and already_answered(q,users):
            return self._fallback('question_already_answered', [], raw, checked)
        if q and len(self.asked_questions) >= self.max_clarifications:
            return self._fallback('clarification_limit', [], raw, checked)
        if self.latched_urgent_action:
            expected = self.latched_urgent_risk
            if target['risk_level'] != expected:
                return self._fallback('preserve_established_urgent_action', [], raw, checked)
        self.generated_history.append({'role': 'assistant', 'content': raw})
        if q:
            self.asked_questions.append(q)
            self.pending_question = True
        else:
            self.closed = True
        return {'controller_version': CONTROLLER_VERSION, 'response_source': 'model',
                'raw_model_output': raw, 'model_check': checked, 'delivered_output': deepcopy(target),
                'action': self.latched_urgent_action or output_action(target), 'stop_reason': 'clarify' if q else 'model_ended_dialogue',
                'quality_errors': [], 'closed': self.closed, 'model_output_accepted': True,
                'clarifications_asked': len(self.asked_questions)}
