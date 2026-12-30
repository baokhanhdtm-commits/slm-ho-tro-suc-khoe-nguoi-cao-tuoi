import os,sys,json,re,hashlib,time
from pathlib import Path
from score import P,save,rows,check,digest
os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HOME=str(P/'.hf'),HF_HUB_DISABLE_TELEMETRY='1',TOKENIZERS_PARALLELISM='false')
ROOT=P.parents[1]
BASE=ROOT/'models/Qwen2.5-1.5B-Instruct'
PROMPT=(P/'prompt.txt').read_text(encoding='utf8').strip()
def messages(inp):
    check(set(inp)=={'cau','so_do'} and set(inp['so_do'])=={'nhip_tim','spo2','gio_do'})
    return [{'role':'system','content':PROMPT},{'role':'user','content':json.dumps(inp,ensure_ascii=False,separators=(',',':'))}]
def verify():
    check((P/'candidate.json').read_bytes()==(P/'releases/R2/candidate.json').read_bytes())
    manifest=json.loads((P/'candidate.json').read_text(encoding='utf8'))
    check(manifest['version']=='R2' and manifest['status']=='frozen_for_baseline')
    for n,h in manifest['files'].items():
        check(Path(n).name==n and hashlib.sha256((P/n).read_bytes()).hexdigest()==h)
def local_base():
    check(BASE.resolve().is_relative_to(ROOT))
    if not (BASE/'config.json').is_file() or not list(BASE.glob('*.safetensors')):
        raise SystemExit('Missing local original Qwen2.5-1.5B-Instruct (no download attempted)')
    c=json.loads((BASE/'config.json').read_text())
    check(c['model_type']=='qwen2' and c['hidden_size']==1536 and c['num_hidden_layers']==28)
    # Architecture alone does not establish original weights.
    provenance=json.loads((P/'base_source.json').read_text(encoding='utf8-sig'))
    check(provenance['model']=='Qwen/Qwen2.5-1.5B-Instruct' and provenance['revision'] and provenance['confirmed_by'])
    for f in BASE.glob('*.safetensors'):
        h=hashlib.sha256()
        with f.open('rb') as stream:
            for buf in iter(lambda:stream.read(1048576),b''):h.update(buf)
        check(h.hexdigest()==provenance['sha256'][f.name])
    return provenance['revision']
def run(split,tag,adapter=None):
    verify()
    check(re.fullmatch('[a-z0-9_]+',tag))
    data=rows(P/(split+'.jsonl'))
    check(len(data)==80)
    for inp in data:messages(inp)
    print('Inputs ready',split,len(data))
    revision=local_base()
    import torch,transformers
    from transformers import AutoTokenizer, AutoModelForCausalLM
    dev='cuda' if torch.cuda.is_available() else 'cpu'
    tok=AutoTokenizer.from_pretrained(BASE,local_files_only=True)
    model=AutoModelForCausalLM.from_pretrained(BASE,local_files_only=True,torch_dtype=torch.float16 if dev=='cuda' else torch.float32,use_safetensors=True).to(dev)
    if adapter:
        from peft import PeftModel
        model=PeftModel.from_pretrained(model,adapter,local_files_only=True)
    model.eval()
    def predict():
        for j,inp in enumerate(data,1):
            chat=tok.apply_chat_template(messages(inp),tokenize=False,add_generation_prompt=True)
            x=tok(chat,return_tensors='pt',add_special_tokens=False).to(dev)
            start=time.perf_counter()
            with torch.inference_mode():
                out=model.generate(**x,do_sample=False,max_new_tokens=256,pad_token_id=tok.eos_token_id)
            ids=out[0,x.input_ids.shape[1]:].tolist()
            yield dict(id=split[-1].upper()+f'{j:03}' if split!='validation' else f'V{j:03}',input=inp,raw=tok.decode(ids,skip_special_tokens=True),tokens=len(ids),seconds=time.perf_counter()-start,model=tag,base=revision,prompt=digest(PROMPT),device=dev,transformers=transformers.__version__)
    save(P/(split+'-'+tag+'.jsonl'),predict())
if __name__=='__main__':
    if len(sys.argv)==1:run('validation','base')
    else:
        tag=sys.argv[1]
        check(re.fullmatch(r'checkpoint-[0-9]+',tag))
        run('validation',tag.replace('-','_'),P/'training'/tag)
