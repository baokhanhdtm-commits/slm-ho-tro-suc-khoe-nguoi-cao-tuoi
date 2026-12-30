"""Offline Vietnamese STT pilot. Run from the repository with Python 3.13."""
import argparse
from datetime import datetime, timezone
import gc
import importlib.metadata
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stt.core import OUTPUT, OfflineSTT, local_model, make_backend_input, sha, word_errors

CASES = json.loads(Path(__file__).with_name('pilot_cases.json').read_text(encoding='utf-8'))


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def new_run(label):
    path = OUTPUT / 'runs' / (datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '_' + label)
    path.mkdir(parents=True, exist_ok=False)
    return path


def audio_file(case_id):
    if case_id not in {c['id'] for c in CASES}:
        raise ValueError('Case must be A01 through A12')
    return OUTPUT / 'audio' / (case_id + '.wav')


def check_environment():
    result = {'checked_at_utc': datetime.now(timezone.utc).isoformat(),
              'python': sys.version, 'executable': sys.executable, 'platform': platform.platform(),
              'microphone_recorded': False, 'speech_accuracy_measured': False,
              'packages': {}, 'cached_models': {}, 'network_download_allowed': False}
    for package in ('faster-whisper', 'ctranslate2', 'av', 'numpy', 'PyAudio', 'huggingface-hub'):
        try:
            result['packages'][package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            result['packages'][package] = None
    for size in ('tiny', 'base', 'small', 'medium'):
        try:
            result['cached_models'][size] = {'ready': True, 'path': str(local_model(size))}
        except Exception as exc:
            result['cached_models'][size] = {'ready': False, 'error': str(exc)}
    required = all(result['packages'].values())
    models = all(result['cached_models'][s]['ready'] for s in ('base', 'small'))
    try:
        from stt.denoise import RNNoiseDenoiser
        result['rnnoise_runtime'] = {'ready': True, 'settings': RNNoiseDenoiser().settings}
    except Exception as exc:
        result['rnnoise_runtime'] = {'ready': False, 'error': str(exc)}
    write_json(OUTPUT / 'environment.json', result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print('RNNoise runtime ready:', result['rnnoise_runtime']['ready'])
    print('STT environment ready:', required and models)
    return 0 if required and models else 1


def list_devices():
    import pyaudio
    interface = pyaudio.PyAudio()
    try:
        try:
            default = interface.get_default_input_device_info()['index']
        except OSError:
            default = None
        for index in range(interface.get_device_count()):
            device = interface.get_device_info_by_index(index)
            if device['maxInputChannels'] > 0:
                print(json.dumps({'index': index, 'default': index == default, 'name': device['name'],
                                  'host_api': interface.get_host_api_info_by_index(device['hostApi'])['name'],
                                  'input_channels': device['maxInputChannels'],
                                  'default_sample_rate': device['defaultSampleRate']}, ensure_ascii=False))
    finally:
        interface.terminate()


def record_audio(path, seconds=12, device_index=None):
    """Called only by an explicit interactive record/collect command, never on import."""
    import pyaudio
    path = Path(path)
    if path.exists():
        raise FileExistsError(f'Existing recording preserved: {path}')
    if not 2 <= seconds <= 30:
        raise ValueError('Choose a recording length between 2 and 30 seconds')
    interface = pyaudio.PyAudio()
    stream = None
    try:
        device = (interface.get_default_input_device_info() if device_index is None
                  else interface.get_device_info_by_index(device_index))
        device_index = int(device['index'])
        choice = None
        for rate in dict.fromkeys((16000, int(device['defaultSampleRate']))):
            for channels in (1, 2):
                if channels > device['maxInputChannels']:
                    continue
                try:
                    if interface.is_format_supported(rate, input_device=device_index,
                                                     input_channels=channels, input_format=pyaudio.paInt16):
                        choice = rate, channels
                        break
                except ValueError:
                    pass
            if choice:
                break
        if choice is None:
            raise RuntimeError('Input device does not support PCM16 at 16kHz or its default rate')
        rate, channels = choice
        width = interface.get_sample_size(pyaudio.paInt16)
        stream = interface.open(format=pyaudio.paInt16, channels=channels, rate=rate,
                                input=True, input_device_index=device_index, frames_per_buffer=1024)
        print(f'DANG THU {seconds:g}s - hay doc ngay. (Ctrl+C de huy)', flush=True)
        frames = []
        remaining = int(seconds * rate)
        started = time.perf_counter()
        while remaining:
            count = min(1024, remaining)
            block = stream.read(count, exception_on_overflow=True)
            if len(block) != count * channels * width:
                raise RuntimeError('Incomplete audio block; no complete recording saved')
            frames.append(block)
            remaining -= count
        elapsed = time.perf_counter() - started
        stream.stop_stream()
        stream.close()
        stream = None
        path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation also protects a recording created since the first check.
        with path.open('xb') as raw:
            with wave.open(raw, 'wb') as wav:
                wav.setnchannels(channels)
                wav.setsampwidth(width)
                wav.setframerate(rate)
                wav.writeframes(b''.join(frames))
        metadata = {'audio_path': str(path.resolve()), 'audio_sha256': sha(path),
                    'device_name': device['name'], 'device_index': device_index,
                    'sample_rate_hz': rate, 'channels': channels, 'sample_width_bytes': width,
                    'duration_seconds': int(seconds * rate) / rate,
                    'capture_wall_seconds': elapsed, 'recorded_at_utc': datetime.now(timezone.utc).isoformat(),
                    'speaker_description': 'Not yet documented; do not assume an older adult or regional accent',
                    'recording_kind': 'User-initiated microphone capture for an STT pilot'}
        write_json(path.with_suffix('.recording.json'), metadata)
        print('Da luu:', path)
        return metadata
    finally:
        if stream is not None:
            stream.stop_stream()
            stream.close()
        interface.terminate()


def collect(args, single=False):
    selected = [c for c in CASES if c['id'] == args.case] if single else CASES
    for case in selected:
        path = audio_file(case['id'])
        if path.exists():
            if single and args.retake:
                answer = input('Nhap THU LAI de luu ban cu vao history va thu ban moi: ').strip()
                if answer != 'THU LAI':
                    print('Giu nguyen ban thu cu.')
                    return
                history = path.parent / 'history' / datetime.now().strftime('%Y%m%d_%H%M%S_%f')
                history.mkdir(parents=True, exist_ok=False)
                path.rename(history / path.name)
                metadata = path.with_suffix('.recording.json')
                if metadata.exists():
                    metadata.rename(history / metadata.name)
                print('Ban cu:', history, '; ban chep cu can doi chieu lai sau khi thu moi.')
            else:
                print('Giu nguyen ban thu da co:', path)
                continue
        print(f"\n{case['id']} | {case['focus']}\n{case['script']}")
        if case['condition'] == 'silence':
            print('GIU IM LANG, khong doc huong dan trong ca nay.')
        answer = input('Enter de bat dau thu; q de dung: ').strip().lower()
        if answer == 'q':
            break
        if answer:
            print('Chua bat dau thu. Chay lai lenh khi san sang.')
            break
        record_audio(path, args.seconds, args.device)


def review_references(args):
    import winsound
    ref_path = OUTPUT / 'references.json'
    references = json.loads(ref_path.read_text(encoding='utf-8')) if ref_path.exists() else {}
    selected = [c for c in CASES if c['id'] == args.case] if args.case else CASES
    for case in selected:
        path = audio_file(case['id'])
        if not path.exists():
            raise FileNotFoundError(f'Record this case first: {path}')
        digest = sha(path)
        existing = references.get(case['id'], {})
        if not args.redo and existing.get('human_listened') and existing.get('audio_sha256') == digest:
            print('Da co ban chep da nghe/doi chieu:', case['id'])
            continue
        print(f"\n{case['id']} | Nghe WAV roi go dung loi thuc nghe, khong chep kich ban mac dinh.")
        winsound.PlaySound(str(path), winsound.SND_FILENAME)
        print('Nhap <silence> neu KHONG co loi noi; r de nghe lai; q de dung.')
        while True:
            text = input('Ban chep: ').strip()
            if text == 'q':
                return
            if text == 'r':
                winsound.PlaySound(str(path), winsound.SND_FILENAME)
                continue
            if not text:
                print('De trong chua phai ban chep im lang da xac nhan.')
                continue
            silence = text == '<silence>'
            if silence != (case['condition'] == 'silence'):
                print('Ban thu khac dieu kien ca. Thu lai ca nay thay vi gan nhan sai.')
                continue
            references[case['id']] = {'text': '' if silence else text, 'human_listened': True,
                                      'expected_silence': silence, 'audio_sha256': digest,
                                      'verified_at_utc': datetime.now(timezone.utc).isoformat()}
            write_json(ref_path, references)
            break
    print('Ban chep luu tai:', ref_path)


def make_engine(args, model=None):
    return OfflineSTT(model or args.model, cpu_threads=args.threads, denoise=getattr(args, 'denoise', 'none'))


def recognize(engine, path, run, relative_name):
    if engine.settings.get('denoise', 'none') == 'rnnoise':
        derived = run / 'denoised' / (str(relative_name) + '.rnnoise.wav')
        return engine.transcribe(path, denoised_path=derived)
    return engine.transcribe(path)


def denoise_file(args):
    from stt.denoise import RNNoiseDenoiser
    run = new_run('rnnoise_audio_only')
    result = RNNoiseDenoiser().denoise_file(args.audio, run / 'denoised.wav')
    write_json(run / 'preprocessing.json', result)
    print('Am thanh da khu nhieu:', result['denoised_audio_path'])
    print('Chua chay STT hoac so sanh chat luong.')


def transcribe_file(args):
    mode = getattr(args, 'denoise', 'none')
    label = args.model + ('_rnnoise' if mode == 'rnnoise' else '') + '_transcribe'
    run = new_run(label)
    engine = make_engine(args)
    result = recognize(engine, args.audio, run, args.audio.name)
    path = run / 'result.json'
    write_json(path, result)
    print('\nVOICE -> TEXT:', result['text'] or '[Khong nhan duoc loi noi]')
    print(f"Xu ly file: {result['file_processing_seconds']:.3f}s; RTF: {result['rtf']:.3f}")
    print(f"Nap model rieng: {result['model_load_seconds']:.3f}s")
    print('Ket qua:', path)


def transcribe_folder(args):
    folder = args.folder.resolve()
    if not folder.is_dir():
        raise NotADirectoryError(folder)
    extensions = {'.wav', '.mp3', '.m4a', '.flac', '.ogg', '.opus', '.aac', '.wma'}
    paths = folder.rglob('*') if args.recursive else folder.iterdir()
    paths = sorted((p for p in paths if p.is_file() and p.suffix.lower() in extensions),
                   key=lambda p: p.relative_to(folder).as_posix().casefold())
    if not paths:
        raise ValueError(f'No supported audio files in {folder}; add recordings first')
    mode = getattr(args, 'denoise', 'none')
    run = new_run(args.model + ('_rnnoise' if mode == 'rnnoise' else '') + '_folder')
    report = {'started_at_utc': datetime.now(timezone.utc).isoformat(), 'input_folder': str(folder),
              'input_files': len(paths), 'completed': False, 'all_files_succeeded': False,
              'transcript_human_confirmed': False, 'model_inference_for_health_run': False,
              'denoise_mode': mode,
              'note': 'Uncorrected STT drafts. Noise may produce false text even with suppression; listen/check before backend use.',
              'results': []}
    write_json(run / 'results.json', report)
    print('Thu muc ket qua:', run, flush=True)
    engine = make_engine(args)
    report['model'] = engine.settings
    report['model_load_seconds'] = engine.model_load_seconds
    text_path = run / 'BAN_CHEP.txt'
    with text_path.open('w', encoding='utf-8-sig') as output:
        output.write('BAN CHEP STT - CAN NGHE DOI CHIEU, CHUA XAC NHAN\n\n')
        for index, path in enumerate(paths, 1):
            relative = path.relative_to(folder).as_posix()
            row = {'file': relative, 'source_path': str(path), 'transcript_human_confirmed': False}
            try:
                result = recognize(engine, path, run, relative)
                row.update({'status': result['status'], 'result': result,
                            'review_status': 'pending_audio_check' if result['text'] else 'no_transcript'})
                output.write(f"[{relative}]\n{result['text'] or '[Chua nhan duoc loi noi]'}\n\n")
            except Exception as exc:
                row.update({'status': 'error', 'error_type': type(exc).__name__, 'error': str(exc)})
                output.write(f'[{relative}]\n[LOI XU LY: {type(exc).__name__}: {exc}]\n\n')
            report['results'].append(row)
            output.flush()
            write_json(run / 'results.json', report)
            print(f"[{index}/{len(paths)}] {relative}: {row['status']}", flush=True)
    report['completed'] = True
    report['failed_files'] = sum(r['status'] == 'error' for r in report['results'])
    report['all_files_succeeded'] = report['failed_files'] == 0
    report['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
    write_json(run / 'results.json', report)
    print('Ban chep:', text_path)
    print('So file loi:', report['failed_files'])
    return 0 if report['all_files_succeeded'] else 1


def load_references():
    path = OUTPUT / 'references.json'
    if not path.exists():
        raise FileNotFoundError('Run the review command to listen and enter actual reference transcripts first')
    references = json.loads(path.read_text(encoding='utf-8'))
    for case in CASES:
        audio = audio_file(case['id'])
        reference = references.get(case['id'], {})
        if not audio.exists() or not reference.get('human_listened'):
            raise ValueError(f"Missing recording/listened reference for {case['id']}")
        if reference.get('audio_sha256') != sha(audio):
            raise ValueError(f"Audio changed since reference review: {case['id']}")
        silence = case['condition'] == 'silence'
        if reference.get('expected_silence') != silence or not isinstance(reference.get('text'), str):
            raise ValueError(f"Invalid reference: {case['id']}")
        if silence and reference['text'] or not silence and not reference['text'].strip():
            raise ValueError(f"Reference is inconsistent with case condition: {case['id']}")
    return references


def evaluate(args):
    references = load_references()  # Validate before loading any model.
    run = new_run('comparison')
    print('Minh chung dang ghi:', run, flush=True)
    config = {'started_at_utc': datetime.now(timezone.utc).isoformat(), 'models': args.models,
              'device': 'cpu', 'compute_type': 'int8', 'threads': args.threads,
              'denoise_mode': getattr(args, 'denoise', 'none'),
              'reference_file_sha256': sha(OUTPUT / 'references.json'),
              'reference_text_used_as_decoder_hint': False,
              'scope': 'Small same-speaker pilot; not independent clinical validation or elderly-user performance',
              'wer_normalization': 'NFC, casefold, punctuation to spaces; preserve accents, negation and number forms',
              'measurement': 'Optional denoising + file decode + VAD + consumed STT segments; library/model load separate; no capture/network/LLM time',
              'model_results': {}}
    write_json(run / 'config.json', config)
    predictions = run / 'predictions.jsonl'
    metrics = {'completed': False, 'models': {}}
    write_json(run / 'metrics.json', metrics)
    review_rows = []
    for size in args.models:
        engine = make_engine(args, size)
        total_words = total_errors = 0
        rows = []
        for case in CASES:
            result = recognize(engine, audio_file(case['id']), run, Path(size) / (case['id'] + '.wav'))
            reference = references[case['id']]
            score = word_errors(reference['text'], result['text'])
            row = {'case_id': case['id'], 'condition': case['condition'], 'reference': reference,
                   'result': result, 'score': score}
            with predictions.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
            if not reference['expected_silence']:
                total_words += score['reference_words']
                total_errors += score['errors']
            rows.append(row)
            print(f"{size} {case['id']}: {result['text'] or '[no_speech]'}", flush=True)
            review_rows.append(f"| {size} | {case['id']} | Chưa rà | Chưa rà | Chưa rà | Chưa kết luận |")
        times = [r['result']['file_processing_seconds'] for r in rows]
        duration = sum(r['result']['audio_duration_seconds'] for r in rows)
        metrics['models'][size] = {'cases': len(rows), 'spoken_cases': len(rows) - 1,
                                  'reference_words': total_words, 'word_errors': total_errors,
                                  'corpus_wer': total_errors / total_words if total_words else None,
                                  'spoken_cases_no_transcript': sum(not r['result']['text'] for r in rows if not r['reference']['expected_silence']),
                                  'silence_cases': 1,
                                  'silence_false_speech': sum(bool(r['result']['text']) for r in rows if r['reference']['expected_silence']),
                                  'mean_file_processing_seconds': statistics.mean(times),
                                  'median_file_processing_seconds': statistics.median(times),
                                  'total_audio_seconds': duration, 'total_file_processing_seconds': sum(times),
                                  'aggregate_rtf': sum(times) / duration,
                                  'model_load_seconds': engine.model_load_seconds,
                                  'manual_critical_word_review': 'pending'}
        config['model_results'][size] = engine.settings
        write_json(run / 'config.json', config)
        write_json(run / 'metrics.json', metrics)
        del engine
        gc.collect()
    metrics['completed'] = True
    write_json(run / 'metrics.json', metrics)
    report = [
        '# Rà kết quả STT pilot', '',
        '- Bộ 12 bản thu mô phỏng: 11 có lời nói, một im lặng; chưa đại diện người cao tuổi hoặc ba miền.',
        '- Đọc predictions.jsonl để đối chiếu reference và result.text; metrics.json là số đo chương trình.',
        '- WER theo khoảng trắng vẫn tính khác biệt chữ/số (bảy mươi tám so với 78). Ghi riêng lỗi hình thức và lỗi đổi nghĩa; không xóa lỗi phủ định/số đo để làm đẹp WER.',
        '- Nghe lại khi có sai khác. Điền bảng bên dưới trước khi chọn model. Chưa có chấm lỗi từ quan trọng tự động đáng tin.',
        '- Các bản thu dùng chọn model là dữ liệu phát triển. Cần người/âm thanh mới để đánh giá tổng quát; không gọi đây là tập Test dataset 1.500 mẫu.',
        '', '| Model | Ca | Phủ định | Triệu chứng/diễn biến | Số đo/đơn vị/thời điểm | Nhận xét |',
        '|---|---|---|---|---|---|', *review_rows, '',
        'Model lựa chọn: Chưa quyết định. Căn cứ: chất lượng từ quan trọng trước, WER và thời gian sau.',
        'Môi trường/người đọc/khoảng cách mic/tiếng nền thực tế: Chưa ghi nhận đầy đủ; sinh viên bổ sung.', '']
    (run / 'NHAN_XET.md').write_text('\n'.join(report), encoding='utf-8')
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print('Minh chung so sanh:', run)


def bridge(args):
    if args.latest:
        candidates = list((OUTPUT / 'runs').glob('*/result.json'))
        if not candidates:
            raise FileNotFoundError('No individual transcription result yet')
        path = max(candidates, key=lambda p: p.stat().st_mtime_ns)
    else:
        path = Path(args.result)
    result = json.loads(path.read_text(encoding='utf-8'))
    audio = Path(result['audio_path'])
    if not audio.is_file() or sha(audio) != result['audio_sha256']:
        raise ValueError('Original audio is missing or changed; transcribe/check the current recording first')
    preparation = result.get('preprocessing', {})
    if preparation.get('mode') == 'rnnoise':
        filtered = Path(preparation['denoised_audio_path'])
        if not filtered.is_file() or sha(filtered) != preparation['denoised_audio_sha256']:
            raise ValueError('Filtered audio is missing or changed; transcribe/check it again first')
    payload = make_backend_input(result, confirmed=args.confirmed, age_group=args.age_group,
                                 activity_context=args.activity_context)
    target = path.with_name('backend_input.json')
    write_json(target, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print('Da xuat input; chua goi Qwen:', target)


def main(argv=None):
    # Redirected PowerShell streams may default to cp1252; STT output is Vietnamese.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, 'reconfigure', None)
        if reconfigure:
            reconfigure(encoding='utf-8', errors='backslashreplace')
    parser = argparse.ArgumentParser(description='Vietnamese voice -> text, cached models only, CPU int8')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('check', help='Check installed packages/cached models; no capture/download')
    sub.add_parser('devices', help='List input devices without recording')
    for name in ('record', 'collect'):
        part = sub.add_parser(name)
        if name == 'record':
            part.add_argument('--case', required=True, choices=[c['id'] for c in CASES])
            part.add_argument('--retake', action='store_true', help='Archive old audio before rerecording; interactive confirmation')
        part.add_argument('--seconds', type=float, default=12)
        part.add_argument('--device', type=int, default=None)
    part = sub.add_parser('review', help='Play recordings and enter references based on listening')
    part.add_argument('--case', choices=[c['id'] for c in CASES])
    part.add_argument('--redo', action='store_true')
    part = sub.add_parser('transcribe')
    part.add_argument('--audio', type=Path, required=True)
    part.add_argument('--model', choices=['tiny', 'base', 'small', 'medium'], default='base')
    part.add_argument('--threads', type=int, default=4)
    part.add_argument('--denoise', choices=['none', 'rnnoise'], default='none')
    part = sub.add_parser('batch', help='Transcribe audio files in a folder; keep raw drafts for review')
    part.add_argument('--folder', type=Path, required=True)
    part.add_argument('--model', choices=['tiny', 'base', 'small', 'medium'], default='small')
    part.add_argument('--threads', type=int, default=4)
    part.add_argument('--recursive', action='store_true')
    part.add_argument('--denoise', choices=['none', 'rnnoise'], default='none')
    part = sub.add_parser('denoise', help='Save RNNoise-filtered WAV only; no STT or comparison')
    part.add_argument('--audio', type=Path, required=True)
    part = sub.add_parser('evaluate')
    part.add_argument('--models', nargs='+', choices=['base', 'small'], default=['base', 'small'])
    part.add_argument('--threads', type=int, default=4)
    part.add_argument('--denoise', choices=['none', 'rnnoise'], default='none')
    part = sub.add_parser('bridge', help='Export confirmed text to five input fields; no model inference')
    source = part.add_mutually_exclusive_group(required=True)
    source.add_argument('--result', type=Path)
    source.add_argument('--latest', action='store_true')
    part.add_argument('--confirmed', action='store_true')
    part.add_argument('--age-group', default=None)
    part.add_argument('--activity-context', default=None)
    args = parser.parse_args(argv)
    try:
        if args.command == 'check':
            return check_environment()
        if args.command == 'devices':
            list_devices()
        elif args.command in ('record', 'collect'):
            collect(args, single=args.command == 'record')
        elif args.command == 'review':
            review_references(args)
        elif args.command == 'transcribe':
            transcribe_file(args)
        elif args.command == 'denoise':
            denoise_file(args)
        elif args.command == 'batch':
            return transcribe_folder(args)
        elif args.command == 'evaluate':
            evaluate(args)
        elif args.command == 'bridge':
            bridge(args)
        return 0
    except (KeyboardInterrupt, EOFError):
        print('\nDa dung theo yeu cau. Khong danh dau hoan thanh ban thu/danh gia con do.', file=sys.stderr)
        return 130
    except Exception as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        print('Chua hoan thanh thao tac. Giu loi nay lam minh chung; khong tu tai model hay sinh loi noi thay the.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
