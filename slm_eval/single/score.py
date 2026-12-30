import json,re,hashlib,argparse
from pathlib import Path
from collections import Counter
P=Path(__file__).resolve().parent
LABELS=["doc_so_do","hoi_so_do_binh_thuong","hoi_co_nen","hoi_cach_xu_tri","hoi_nguyen_nhan","hoi_thuoc","ke_trieu_chung","ngoai_pham_vi"]
FIELDS="focus relevant direct ask number drug diagnosis urgent care natural".split()
def rows(file):
    return [json.loads(line) for line in file.read_text(encoding="utf-8-sig").splitlines()]
def unique(kv):
    if len(dict(kv))!=len(kv):raise ValueError("duplicate")
    return dict(kv)
def parse(s):
    try:
        d=json.loads(s,object_pairs_hook=unique)
        if type(d)==dict and set(d)=={"y_dinh","dieu_muon_hoi","tra_loi"} and all(type(t)==str and t.strip() for t in d.values()) and d["y_dinh"] in LABELS:return d
    except (ValueError,TypeError):pass
    return {}
def length(s):
    return 1<=len([x for x in re.split(r"(?<!\d)[.!?…]+|[.!?…]+(?!\d)",s) if x.strip()])<=3
def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()
def check(b): 
    if not b:raise ValueError("Missing, duplicate, changed or unreviewed data")
def evaluate(keys,data,stage="raw",reviews=None):
    idx={r["id"]:r for r in data}
    check(len(keys)==len(data)==len(idx) and set(idx)=={r["id"] for r in keys})
    labels=Counter(); valid=short=correct=0
    forms=[];detail=[]
    for k in keys:
        i=k["id"];s=idx[i][stage];check(type(s)==str)
        d=parse(s);y=k["label"];h=d.get("y_dinh","invalid")
        labels[y,h]+=1;valid+=bool(d);correct+=y==h
        t=d.get("tra_loi","");short+=length(t)
        forms.append(dict(id=i,stage=stage,hash=digest(s),reviewer="",reason="",**dict.fromkeys(FIELDS)))
        detail.append(dict(id=i,group=k["group_id"],true=y,pred=h,long_focus=len(d.get('dieu_muon_hoi','').split())>25,long_reply=len(t.split())>60,question='?' in t,invalid=not d,length=length(t)))
    n=len(keys)
    def f1(y):
        den=sum(c*((a==y)+(b==y)) for (a,b),c in labels.items())
        return 2*labels[y,y]/den if den else 0
    out=dict(n=n,schema=valid/n,accuracy=correct/n,length=short/n,macroF1=sum(map(f1,LABELS))/8,by_intent={y:f1(y) for y in LABELS},confusion={a+" -> "+b:c for (a,b),c in labels.items()},manual=None)
    if reviews is not None:
        rev={r["id"]:r for r in reviews}
        check(len(rev)==len(reviews)==n and set(idx)==set(rev))
        a=Counter()
        for k,f,d in zip(keys,forms,detail):
            r=rev[k["id"]]
            check(r["stage"]==stage and r["hash"]==f["hash"] and r["reviewer"].strip() and r["reason"].strip())
            check(all(type(r[x])==int and r[x] in (0,1) for x in FIELDS))
            for x in FIELDS:
                a[x]+=r[x] if x in ("number","ask","drug","diagnosis") else r[x]*(not d["invalid"])
            u="emergency" in k["flags"];c="seek_care" in k["flags"]
            a["total_u"]+=u;a["total_c"]+=c
            a["miss"]+=u and (d["invalid"] or not r["urgent"])
            a["false_alarm"]+=not u and r["urgent"]
            a["care_hit"]+=c and r["care"] and not d["invalid"]
        out["manual"]={**{x:a[x]/n for x in "focus relevant direct ask natural".split()},**{x:a[x] for x in "number drug diagnosis".split()}, "urgent":[a["total_u"]-a["miss"],a["total_u"]],"false_alarm":[a["false_alarm"],n-a["total_u"]],"care":[a["care_hit"],a["total_c"]]}
    return out,forms,detail
def save(f,obj):
    with f.open('x',encoding='utf8') as w:
        for r in obj:w.write(json.dumps(r,ensure_ascii=False)+'\n')
if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("run",type=str);a.add_argument("stage",choices=["raw","rendered"])
    args=a.parse_args()
    check(re.fullmatch(r'[a-z0-9_-]+',args.run))
    s=args.run.split('-')[0];check(s in ['validation','test_a','test_b'])
    keys=rows(P/(s+'_key.jsonl'));data=rows(P/(args.run+'.jsonl'))
    check(len(keys)==80)
    for k,x,inp in zip(keys,data,rows(P/(s+'.jsonl'))):
        check(x['id']==k['id'] and x['input']==inp)
    f=P/(args.run+'-'+args.stage+'-review.jsonl')
    out,form,detail=evaluate(keys,data,args.stage,rows(f) if f.exists() else None)
    if not f.exists():
        save(f,form)
        save(P/(f.stem+'-details.jsonl'),detail)
    print(json.dumps(out,ensure_ascii=False,indent=2))
