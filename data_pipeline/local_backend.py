"""Shared T4-06 input/output adapter and loopback-only Ollama transport."""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from data_pipeline.policy.contract import build_input, load_policy, validate_input, validate_target

MODEL = 'qwen2.5:1.5b'
PROMPT_VERSION = 't4-06-vi-explicit-20261117'
BASE_URL = 'http://127.0.0.1:11434'
POLICY = load_policy()
OUTPUT_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': POLICY['target_fields'],
    'properties': {
        'intent': {'type': 'string', 'enum': POLICY['intents']},
        'emotion': {'type': 'string', 'enum': POLICY['emotions']},
        'risk_level': {'type': ['string', 'null'], 'enum': POLICY['risk_levels']},
        'risk_reason': {'type': 'string', 'minLength': 1},
        'recommendation': {'type': 'string', 'minLength': 1},
        'follow_up_question': {'type': ['string', 'null']},
    },
}
SYSTEM_PROMPT = '''Bạn hỗ trợ nhận định sức khỏe ban đầu cho người cao tuổi Việt Nam, không chẩn đoán chắc chắn hoặc kê thuốc/đổi liều.
Nội dung risk_reason, recommendation và follow_up_question (khi có) bắt buộc viết bằng tiếng Việt có dấu, dễ hiểu cho người cao tuổi. Không chuyển sang tiếng Trung hoặc ngôn ngữ khác. Giữ nguyên tên trường JSON và các giá trị enum theo quy ước dưới đây.
User đầu là JSON gồm speech_text, age_group, activity_context, heart_rate_bpm, spo2_percent. Những lượt sau là thông tin người dùng làm rõ. Chỉ dùng thông tin đã có trong lịch sử.
Chỉ trả JSON sáu trường: intent, emotion, risk_level, risk_reason, recommendation, follow_up_question. Không thêm markdown hoặc mã nội bộ.
intent: report_symptom, request_guidance, report_vital_abnormality, measurement_issue.
emotion: unclear, worried_anxious, fearful, frustrated, neutral_calm, sad_low_mood, positive. Chỉ chọn cảm xúc có bằng chứng bằng lời; thiếu thì unclear.
risk_level: LOW, MEDIUM, HIGH, CRITICAL hoặc null. Số thiếu là null, không thay bằng 0. Không suy mức cảnh báo chỉ từ một con số; không tự tạo ngưỡng số đo.
Quy ước nghiên cứu: CRITICAL khi đang hồi hộp kèm đau ngực/khó thở/sắp ngất, hoặc khó thở nặng phải ngắt lời/ngực nặng thắt chặt; hướng tìm cấp cứu tại địa phương ngay, follow_up_question=null.
HIGH: khó thở tăng hơn thường ngày hoặc đợt hồi hộp kèm dấu hiệu cảnh báo đã dừng nhưng chưa được đánh giá; liên hệ y tế ngay, không chờ trả lời thêm hay đủ số đo.
MEDIUM: cơn hồi hộp ngắn tái diễn, hiện đã hết và không có dấu hiệu cảnh báo đi kèm theo lời kể; sắp xếp đánh giá. Không tự mở rộng chỉ để cân bằng nhãn.
LOW chỉ khi đủ điều kiện theo dõi thường quy theo lời kể, diễn biến rõ, không có triệu chứng/đợt mới, phép đo dùng được và không có hướng dẫn cá nhân khác đã biết. Không bảo đảm hoàn toàn khỏe từ hai số đo.
Chưa đủ căn cứ thì risk_level=null; nêu rõ điều chưa biết và bước hỗ trợ. Không suy bệnh từ lỗi cảm biến, số cũ hoặc thiếu dữ liệu. Triệu chứng cần hỗ trợ ngay không đợi đo lại.
Hỏi một điểm chưa biết có ảnh hưởng hướng dẫn, không hỏi lặp. Tối đa hai lần hỏi làm rõ; có thể dừng sớm khi không thể xác minh. Khi dừng mà còn chưa phân mức, follow_up_question=null và hướng liên hệ hỗ trợ trực tiếp; không hỏi vòng lặp.
Không tự điền lời nói hoặc số liệu. Giữ thông tin đã xác nhận khi có câu trả lời bổ sung. Trả lời rõ, ngắn và dễ hiểu cho bác.'''


def _opener(url):
    host = urllib.parse.urlparse(url).hostname
    if host not in ('127.0.0.1', 'localhost', '::1'):
        raise ValueError('This research backend only permits local loopback Ollama URLs')
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def server_info(base_url=BASE_URL):
    opener = _opener(base_url)
    result = {}
    for key, path in [('version', '/api/version'), ('models', '/api/tags')]:
        with opener.open(base_url.rstrip('/') + path, timeout=10) as response:
            result[key] = json.loads(response.read().decode('utf-8'))
    return result


def telemetry_to_input(event, speech_text=None):
    """Measurement status must be explicit. A timestamp/number alone is not enough."""
    if not isinstance(event, dict):
        raise TypeError('Telemetry event must be an object')
    transcript = event.get('speech_text') if speech_text is None else speech_text
    measurements = event.get('measurements')
    if measurements is None:
        statuses = event.get('measurement_status', {})
        measurements = {
            'heart_rate_bpm': {'value': event.get('bpm'), 'status': statuses.get('heart_rate_bpm', 'not_provided')},
            'spo2_percent': {'value': event.get('spo2'), 'status': statuses.get('spo2_percent', 'not_provided')},
        }
    payload, provenance, errors = build_input(
        transcript, event.get('age_group'), event.get('activity_context'), measurements)
    if not isinstance(transcript, str) or not transcript.strip():
        return {'status': 'no_transcript', 'input': None, 'provenance': provenance,
                'errors': errors, 'fall_event': event.get('fall_detected') is True}
    input_errors = validate_input(payload)
    return {'status': 'invalid_input' if input_errors else 'ready', 'input': payload,
            'provenance': provenance, 'errors': errors, 'fall_event': event.get('fall_detected') is True}


def make_messages(payload, previous_messages=None):
    errors = validate_input(payload)
    if errors:
        raise ValueError('; '.join(errors))
    return [{'role': 'system', 'content': SYSTEM_PROMPT}] + (previous_messages or []) + [
        {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]


def output_action(target):
    if not isinstance(target, dict):
        return None
    risk = target.get('risk_level')
    if risk not in POLICY['risk_levels']:
        return None
    return {'CRITICAL': 'emergency_now', 'HIGH': 'urgent_contact',
            'MEDIUM': 'planned_assessment', 'LOW': 'routine_monitoring'}.get(
        risk, 'clarify' if target.get('follow_up_question') else 'handoff_unresolved')


def language_script_check(target):
    """Flag Han script in user-facing fields; absence does not establish Vietnamese."""
    fields = ('risk_reason', 'recommendation', 'follow_up_question')
    flagged = [key for key in fields if isinstance(target, dict)
               and isinstance(target.get(key), str)
               and re.search(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]', target[key])]
    return {'method': 'Han-script heuristic on user-facing fields, not language identification',
            'flagged': bool(flagged), 'flagged_fields': flagged,
            'status': 'flagged_han_script' if flagged else
                      'not_flagged_manual_review_needed' if isinstance(target, dict) else 'not_checked_nonobject'}


def check_output(raw, clarification_rounds=0):
    """Keep raw output unchanged. Contract checks are not clinical validation."""
    try:
        target = json.loads(raw)
    except (TypeError, ValueError) as exc:
        return {'json_valid': False, 'contract_valid': False, 'target': None,
                'action': None, 'errors': ['invalid JSON: ' + str(exc)],
                'language_script_check': language_script_check(None)}
    action = output_action(target)
    errors = validate_target(target, action)
    if isinstance(target, dict) and target.get('follow_up_question') and clarification_rounds >= POLICY['dialogue']['max_focused_clarifications']:
        errors.append('clarification cap exceeded: do not continue the question loop')
    return {'json_valid': True, 'contract_valid': not errors, 'target': target,
            'action': action, 'errors': errors,
            'language_script_check': language_script_check(target)}


def call_ollama(messages, model=MODEL, base_url=BASE_URL, output_format='schema', timeout=120,
                temperature=0, seed=42, num_predict=512):
    if not messages or messages[-1].get('role') != 'user':
        raise ValueError('The inference prefix must end with user, never the expected answer')
    payload = {'model': model, 'messages': messages, 'stream': False, 'keep_alive': '5m',
               'options': {'temperature': temperature, 'seed': seed, 'num_ctx': 4096, 'num_predict': num_predict}}
    if output_format == 'schema':
        payload['format'] = OUTPUT_SCHEMA
    elif output_format == 'json':
        payload['format'] = 'json'
    elif output_format != 'none':
        raise ValueError('Unknown output format')
    req = urllib.request.Request(base_url.rstrip('/') + '/api/chat',
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'), headers={'Content-Type': 'application/json'})
    start = time.perf_counter()
    with _opener(base_url).open(req, timeout=timeout) as response:
        body = json.loads(response.read().decode('utf-8'))
    elapsed = time.perf_counter() - start
    content = body.get('message', {}).get('content')
    if not isinstance(content, str):
        raise ValueError('Ollama response has no text message.content')
    return {'raw': content, 'wall_seconds': elapsed,
            'ollama_stats': {k: body.get(k) for k in ['model', 'done', 'done_reason', 'total_duration',
                'load_duration', 'prompt_eval_count', 'prompt_eval_duration', 'eval_count', 'eval_duration']}}
