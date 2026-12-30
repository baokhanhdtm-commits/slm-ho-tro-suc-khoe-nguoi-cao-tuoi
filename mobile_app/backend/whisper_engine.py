"""Local-file/cached-model STT. No reference text or clinical correction in decoding."""
import hashlib
import os
from pathlib import Path
import re
import time
import unicodedata

# Scope these settings to this process. Missing weights must fail, never download.
os.environ['HF_HUB_OFFLINE']='1'
os.environ['HF_DATASETS_OFFLINE']='1'

ROOT=Path(__file__).resolve().parents[2]
OUTPUT=ROOT/'outputs/tuan4/stt'
RATE=16000


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def local_model(size):
    from huggingface_hub import snapshot_download
    if size not in ('tiny','base','small','medium'):
        raise ValueError('Choose a multilingual cached model: tiny/base/small/medium')
    # New hub versions also check unneeded repository docs unless filtered.
    repo_id='Systran/faster-whisper-'+size
    patterns=['config.json','model.bin','tokenizer.json','vocabulary.*','preprocessor_config.json']
    # Prefer a project-local cache for the mobile demo; retain support for the
    # existing per-user Hugging Face cache so current offline setups keep working.
    try:
        path=Path(snapshot_download(repo_id=repo_id,cache_dir=ROOT/'mobile_app'/'models'/'huggingface',
            local_files_only=True,allow_patterns=patterns))
    except Exception:
        path=Path(snapshot_download(repo_id=repo_id,local_files_only=True,allow_patterns=patterns))
    for name in ('config.json','model.bin','tokenizer.json'):
        if not (path/name).is_file():raise FileNotFoundError(f'Incomplete local model: {path/name}')
    return path


class OfflineSTT:
    def __init__(self,size='base',device='cpu',compute_type='int8',cpu_threads=4,denoise='none'):
        from faster_whisper import WhisperModel
        if denoise not in ('none','rnnoise'):raise ValueError('Denoise mode must be none or rnnoise')
        self.denoiser=None
        self.denoiser_load_seconds=0.0
        if denoise=='rnnoise':
            from stt.denoise import RNNoiseDenoiser
            started=time.perf_counter()
            self.denoiser=RNNoiseDenoiser()
            self.denoiser_load_seconds=time.perf_counter()-started
        self.model_path=local_model(size)
        self.settings={'size':size,'device':device,'compute_type':compute_type,'cpu_threads':cpu_threads,
                       'model_path':str(self.model_path),'model_revision':self.model_path.name,
                       'language':'vi','task':'transcribe','beam_size':5,'temperature':0,
                       'vad_filter':True,'vad_min_silence_duration_ms':500,
                       'condition_on_previous_text':False,'local_files_only':True,
                       'reference_or_hotwords_supplied':False,'denoise':denoise,
                       'denoiser_settings':self.denoiser.settings if self.denoiser else None}
        started=time.perf_counter()
        self.model=WhisperModel(str(self.model_path),device=device,compute_type=compute_type,
                                cpu_threads=cpu_threads,local_files_only=True)
        self.model_load_seconds=time.perf_counter()-started

    def transcribe(self,audio_path,*,denoised_path=None,max_duration_seconds=120):
        import numpy as np
        from faster_whisper.audio import decode_audio
        audio_path=Path(audio_path).resolve()
        if not audio_path.is_file():raise FileNotFoundError(audio_path)
        preparation={'mode':'none','preprocessing_seconds':0.0}
        stt_path=audio_path
        if self.settings.get('denoise','none')=='rnnoise':
            if denoised_path is None:raise ValueError('Supply denoised_path to preserve the filtered recording')
            preparation=self.denoiser.denoise_file(audio_path,denoised_path)
            stt_path=Path(preparation['denoised_audio_path'])
        started=time.perf_counter()
        audio=decode_audio(str(stt_path),sampling_rate=RATE)
        decode_seconds=time.perf_counter()-started
        if audio.size==0 or not np.isfinite(audio).all():raise ValueError('Empty or invalid decoded audio')
        duration=len(audio)/RATE
        if not 0.25<=duration<=max_duration_seconds:
            raise ValueError(f'Recordings must be between 0.25 and {max_duration_seconds:g} seconds')
        peak=float(np.max(np.abs(audio)))
        metadata={'audio_path':str(audio_path),'audio_sha256':sha(audio_path),'audio_duration_seconds':duration,
                  'decoded_sample_rate_hz':RATE,'model':self.settings,'model_load_seconds':self.model_load_seconds,
                  'decode_seconds':decode_seconds,'peak_abs':peak,
                  'clipped_sample_fraction':float(np.mean(np.abs(audio)>=.999)),
                  'clinical_interpretation_run':False,'text_postcorrection_applied':False,
                  'stt_audio_path':str(stt_path),'preprocessing':preparation,
                  'denoiser_load_seconds':getattr(self,'denoiser_load_seconds',0.0)}
        prep_seconds=preparation['preprocessing_seconds']
        if peak==0:
            return {**metadata,'status':'no_speech','usable_transcript':False,'text':'','segments':[],
                    'transcribe_seconds':0.0,'file_processing_seconds':prep_seconds+decode_seconds,
                    'rtf':(prep_seconds+decode_seconds)/duration,
                    'note':'STT input is digital silence. This does not establish whether the original recording contained speech.'}
        started=time.perf_counter()
        stream,info=self.model.transcribe(audio,language='vi',task='transcribe',beam_size=5,
            temperature=0,condition_on_previous_text=False,vad_filter=True,
            vad_parameters={'min_silence_duration_ms':500})
        # Iterating forces actual inference; timing only generator creation is wrong.
        segments=[{'start':s.start,'end':s.end,'text':s.text,'avg_logprob':s.avg_logprob,
                   'no_speech_prob':s.no_speech_prob,'compression_ratio':s.compression_ratio} for s in stream]
        seconds=time.perf_counter()-started
        text=' '.join(s['text'].strip() for s in segments).strip()
        return {**metadata,'status':'transcribed' if text else 'no_speech',
                'usable_transcript':bool(text),'text':text,'segments':segments,
                'vad_speech_duration_seconds':getattr(info,'duration_after_vad',None),
                'transcribe_seconds':seconds,'file_processing_seconds':prep_seconds+decode_seconds+seconds,
                'rtf':(prep_seconds+decode_seconds+seconds)/duration,
                'manual_review_required':bool(text),
                'review_points':['phủ định có/không/chưa','triệu chứng và diễn biến','số đo, đơn vị và thời điểm'],
                'note':'Segment probabilities are decoder diagnostics, not calibrated transcription accuracy.'}


def tokenize_for_wer(text):
    # Preserve accents and negation. Do not silently equate different numbers.
    text=unicodedata.normalize('NFC',text).casefold()
    text=re.sub(r'[^\w\s]',' ',text,flags=re.UNICODE)
    return text.split()


def word_errors(reference,hypothesis):
    a,b=tokenize_for_wer(reference),tokenize_for_wer(hypothesis)
    # (total distance, substitutions, deletions, insertions), stable tie-breaking.
    previous=[(j,0,0,j) for j in range(len(b)+1)]
    for i,word in enumerate(a,1):
        current=[(i,0,i,0)]
        for j,other in enumerate(b,1):
            if word==other:current.append(previous[j-1]);continue
            d,s,de,ins=previous[j-1];sub=(d+1,s+1,de,ins)
            d,s,de,ins=previous[j];delete=(d+1,s,de+1,ins)
            d,s,de,ins=current[j-1];insert=(d+1,s,de,ins+1)
            current.append(min((sub,delete,insert),key=lambda x:x[0]))
        previous=current
    distance,sub,de,ins=previous[-1]
    return {'reference_words':len(a),'substitutions':sub,'deletions':de,'insertions':ins,
            'errors':distance,'wer':distance/len(a) if a else None,
            'exact_normalized':a==b}


def make_backend_input(result,*,confirmed=False,age_group=None,activity_context=None,measurements=None):
    from data_pipeline.policy.contract import build_input,validate_input
    if not confirmed:raise ValueError('Listen/check the transcript before confirming it for the backend')
    if not result.get('usable_transcript') or not str(result.get('text','')).strip():
        raise ValueError('No usable transcript; do not fabricate a voice statement')
    payload,provenance,issues=build_input(result['text'],age_group,activity_context,measurements)
    invalid=validate_input(payload)
    if invalid:raise ValueError('; '.join(invalid))
    return {'input':payload,'provenance':provenance,'issues':issues,
            'audio_sha256':result.get('audio_sha256'),'transcript_human_confirmed':True,
            'model_inference_run':False,
            'note':'No age, activity or current vital sign was inferred from the voice.'}
