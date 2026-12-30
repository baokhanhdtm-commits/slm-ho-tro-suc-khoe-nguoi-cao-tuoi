"""Run the validation NF4 baseline with the saved adapter and cached Qwen base."""
import argparse
from functools import lru_cache
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import re
import sys
import unicodedata

from data_pipeline.local_backend import OUTPUT_SCHEMA, check_output


ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = ROOT / 'outputs/qlora_week5_result/qlora_week5_result_20261118T070836Z'
VALIDATION_DIR = ROOT / 'validation_nf4_fp16_results'
MANIFEST = ROOT / 'outputs/tuan4/qlora_ready_v3/manifest.json'
NF4_DEPS = ROOT / '.runtime/nf4-cpu-deps'
CUDA_TORCH = ROOT / '.runtime/nf4-cuda-deps'
SAMPLE = {
    'speech_text': 'Bác đột nhiên thấy nặng ngực, khó thở và vã mồ hôi khi đang ngồi nghỉ.',
    'age_group': '70-79', 'activity_context': 'đang ngồi nghỉ',
    'heart_rate_bpm': 118, 'spo2_percent': 91,
}
VISIBLE_FIELDS = ('risk_reason', 'recommendation', 'follow_up_question')
WORD_PATTERN = re.compile(r'[^\W\d_]+')
VIETNAMESE_LETTERS = frozenset(
    'abcdeghiklmnopqrstuvxyđ'
    'àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩị'
    'òóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ'
)
# Short Vietnamese words without diacritics and the units used by this project.
# Reject unfamiliar unaccented words so code switching such as "match" is caught.
ALLOWED_ASCII_WORDS = frozenset('''
    ai an anh ba ban bao cao cha chao chi chia cho chung coi con cung dai danh dao
    di do dung em ghi gia gian giao hai hay hoa khi khu lan leo lo long mang mau minh mong nay
    ngang ngay nghe ngon nguy nhanh nhau nhi nhu noi oxy qua quan quanh quay quen
    quy ra ranh reo rong sai sang sao sau sinh so sung suy tay tham thang thao
    thay theo thu ti tim tin tivi to tra tram trao trong trung tu u vi vui xa xe
    xem xin xong y yeu
    bpm hr spo mmhg json
'''.split())
RETRY_INSTRUCTIONS = (
    '\nKiểm tra lại trước khi trả lời. Viết toàn bộ lời giải thích, khuyến nghị và câu hỏi '
    'bằng tiếng Việt có dấu. Không chèn từ tiếng Anh, tiếng Trung hay chữ Hán, kể cả khi '
    'trích lời người dùng. Chỉ giữ tên trường, nhãn và đơn vị đo theo quy ước. '
    'Trong phần văn bản, diễn đạt giá trị null bằng tiếng Việt theo ngữ cảnh. '
    'Dùng câu ngắn, giữ đúng dữ kiện đã có và trả về một đối tượng JSON đầy đủ.'
)
GUIDED_OUTPUT_SCHEMA = {
    **OUTPUT_SCHEMA,
    'properties': {
        **OUTPUT_SCHEMA['properties'],
        # LMFE 0.11.3 handles a union as anyOf; the v1 schema uses a list of types.
        'risk_level': {'anyOf': [
            {'type': 'string', 'enum': [value for value in OUTPUT_SCHEMA['properties']['risk_level']['enum']
                                       if value is not None]},
            {'type': 'null'},
        ]},
        'follow_up_question': {'anyOf': [{'type': 'string'}, {'type': 'null'}]},
    },
}


def vietnamese_response(raw):
    """Return the parsed project response only when visible text passes the language gate."""
    checks = check_output(raw)
    if not checks['contract_valid']:
        return None
    response = checks['target']
    for key in VISIBLE_FIELDS:
        text = unicodedata.normalize('NFKC', response[key] or '').lower()
        if any('\u2e80' <= char <= '\u303f' or '\u31c0' <= char <= '\u31ef' for char in text):
            return None
        for word in WORD_PATTERN.findall(text):
            if word in ALLOWED_ASCII_WORDS:
                continue
            if word.isascii() or not set(word) <= VIETNAMESE_LETTERS:
                return None
    return response


@lru_cache(maxsize=1)
def guided_json_tokenizer(tokenizer):
    from transformers import tokenization_utils
    from transformers.tokenization_utils_base import PreTrainedTokenizerBase

    # LM Format Enforcer 0.11.3 imports this class from the Transformers 4 location.
    needs_alias = not hasattr(tokenization_utils, 'PreTrainedTokenizerBase')
    if needs_alias:
        tokenization_utils.PreTrainedTokenizerBase = PreTrainedTokenizerBase
    try:
        from lmformatenforcer.integrations.transformers import (
            build_token_enforcer_tokenizer_data,
            build_transformers_prefix_allowed_tokens_fn,
        )
    finally:
        if needs_alias:
            del tokenization_utils.PreTrainedTokenizerBase
    return build_token_enforcer_tokenizer_data(tokenizer), build_transformers_prefix_allowed_tokens_fn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', choices=('cuda', 'cpu'), default='cuda')
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument('--input-json', type=Path, help='Read the project input JSON from a file.')
    inputs.add_argument('--stdin', action='store_true', help='Read one UTF-8 JSON input from a local caller.')
    parser.add_argument('--output', type=Path, help='Save the response and runtime metadata as JSON.')
    parser.add_argument('--guided-json', action='store_true', help='Constrain generation to the six-field JSON schema.')
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')

    if (NF4_DEPS / 'bitsandbytes').is_dir():
        sys.path.insert(0, str(NF4_DEPS))
    if args.device == 'cuda' and (CUDA_TORCH / 'torch').is_dir():
        sys.path.insert(0, str(CUDA_TORCH))

    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    if args.device == 'cuda' and not torch.cuda.is_available():
        raise SystemExit(f'CUDA chưa sẵn sàng (PyTorch {torch.__version__}). Có thể thử --device cpu.')
    if args.device == 'cpu':
        torch.set_num_threads(min(torch.get_num_threads(), 6))
    device = 'cuda:0' if args.device == 'cuda' else 'cpu'
    dtype = torch.float16 if args.device == 'cuda' else torch.float32
    torch.manual_seed(42)

    config = json.loads((VALIDATION_DIR / 'config.json').read_text(encoding='utf-8-sig'))
    adapter_dir = RUN_DIR / 'best_adapter'
    for name, expected in config['adapter_sha256'].items():
        with (adapter_dir / name).open('rb') as handle:
            if hashlib.file_digest(handle, 'sha256').hexdigest() != expected:
                raise ValueError(f'Adapter không khớp với kết quả validation: {name}')
    system_prompt = json.loads(MANIFEST.read_text(encoding='utf-8'))['training_system_prompt']
    if hashlib.sha256(system_prompt.encode('utf-8')).hexdigest() != config['system_prompt_sha256']:
        raise ValueError('System prompt không khớp cấu hình validation.')
    history = []
    if args.stdin:
        payload = json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
        if isinstance(payload, dict) and set(payload) == {'input', 'history'}:
            history, payload = payload['history'], payload['input']
            if (not isinstance(history, list) or len(history) not in (0, 2, 4)
                    or any(not isinstance(message, dict)
                           or message.get('role') != ('assistant' if i % 2 == 0 else 'user')
                           or not isinstance(message.get('content'), str)
                           for i, message in enumerate(history))):
                raise ValueError('Lịch sử hỏi đáp NF4 không hợp lệ.')
    elif args.input_json:
        payload = json.loads(args.input_json.read_text(encoding='utf-8-sig'))
    else:
        payload = SAMPLE
    if not isinstance(payload, dict) or set(payload) != set(SAMPLE):
        raise ValueError('Đầu vào phải là JSON có đúng năm trường của dự án.')
    # The mobile schema uses floats; the validation prompts represent whole numbers as integers.
    for field in ('heart_rate_bpm', 'spo2_percent'):
        value = payload[field]
        if isinstance(value, float) and value.is_integer():
            payload[field] = int(value)

    model_source = {'revision': config['revision'], 'local_files_only': True, 'trust_remote_code': False}
    tokenizer = AutoTokenizer.from_pretrained(config['model'], **model_source)
    generation_options = dict(config['generation'], use_cache=True)
    if args.guided_json:
        from lmformatenforcer import JsonSchemaParser
        tokenizer_data, prefix_builder = guided_json_tokenizer(tokenizer)
    quantization = BitsAndBytesConfig(
        load_in_4bit=True, bnb_4bit_quant_type='nf4',
        bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=dtype,
    )
    hardware = torch.cuda.get_device_name(0) if args.device == 'cuda' else 'CPU'
    print(f'Đang nạp Qwen NF4 + adapter trên {hardware} ({dtype})...', file=sys.stderr, flush=True)
    base = AutoModelForCausalLM.from_pretrained(
        config['model'], dtype=dtype, device_map={'': device},
        quantization_config=quantization, **model_source,
    )
    if not getattr(base, 'is_loaded_in_4bit', False):
        raise RuntimeError('Base chưa nạp ở chế độ 4 bit.')
    model = PeftModel.from_pretrained(base, str(adapter_dir), is_trainable=False).eval()
    for attempt, instruction in enumerate((system_prompt, system_prompt + RETRY_INSTRUCTIONS), start=1):
        if args.guided_json:
            generation_options['prefix_allowed_tokens_fn'] = prefix_builder(
                tokenizer_data, JsonSchemaParser(GUIDED_OUTPUT_SCHEMA)
            )
        messages = [{'role': 'system', 'content': instruction},
                    {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}, *history]
        prompt = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        tensors = tokenizer(prompt, add_special_tokens=False, return_tensors='pt').to(device)
        with torch.inference_mode():
            output = model.generate(**tensors, **generation_options)
        tokens = output[0, tensors['input_ids'].shape[1]:].tolist()
        response = vietnamese_response(tokenizer.decode(tokens, skip_special_tokens=True).strip())
        ended_with_eos = bool(tokens and tokens[-1] == config['generation']['eos_token_id'])
        if response is not None and ended_with_eos:
            break
        if attempt == 1:
            print('Phản hồi đầu tiên chưa đạt kiểm tra tiếng Việt hoặc cấu trúc JSON. Đang thử lại...',
                  file=sys.stderr, flush=True)
    else:
        raise SystemExit('Chưa tạo được phản hồi tiếng Việt hợp lệ. Vui lòng thử lại.')

    raw = json.dumps(response, ensure_ascii=False, separators=(',', ':'))
    print(raw)
    if args.output:
        result = {
            'model': config['model'], 'revision': config['revision'], 'mode': 'nf4',
            'double_quant': True, 'compute_dtype': str(dtype), 'device': hardware,
            'versions': {name: version(name) for name in ('torch', 'transformers', 'peft', 'bitsandbytes')},
            'adapter_sha256': config['adapter_sha256'], 'generation': config['generation'],
            'guided_json': args.guided_json,
            'input': payload, 'prompt_sha256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
            'generation_attempts': attempt,
            'output_tokens': len(tokens), 'ended_with_eos': ended_with_eos,
            'raw': raw,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'Đã lưu: {args.output}', file=sys.stderr)


if __name__ == '__main__':
    main()
