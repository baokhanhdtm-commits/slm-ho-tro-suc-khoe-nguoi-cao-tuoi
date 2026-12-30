"""Chạy adapter đã train trên câu mới ngoài Validation, chỉ sinh câu trả lời. Không train, không gọi API.

    python so_sanh\\chay_cau_moi.py D:\\graduation_project <thư mục train> --epoch 5 --du-lieu <file.jsonl> [<file.jsonl> ...]
Mỗi dòng dữ liệu cần id và input {cau, so_do}. Bị ngắt thì chạy lại đúng lệnh cũ, script làm tiếp.
Ghi vào <thư mục train>\\cau_moi\\<tên file>_epoch<N>.jsonl
"""
import argparse, ctypes, hashlib, json, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
a.add_argument("goc")
a.add_argument("thu_muc", type=Path)
a.add_argument("--epoch", type=int, required=True)
a.add_argument("--du-lieu", type=Path, nargs="+", required=True)
ts = a.parse_args()
sys.argv = [sys.argv[0], ts.goc, str(ts.thu_muc), "--epoch", str(ts.epoch)]
sys.path.insert(0, str(HERE))
import chay_adapter as ca

qw = ca.qw
tm = ts.thu_muc.resolve()
ch = json.loads((tm / "cau_hinh.json").read_text(encoding="utf-8"))
nhac = (tm / "loi_nhac.txt").read_text(encoding="utf-8")
ma = ca.digest(nhac)
if ma != ch["prompt"]:
    raise SystemExit("loi_nhac.txt không khớp lời nhắc lúc train.")
qw.NHAC = nhac
ad = ca.cac_adapter(tm, ch["epoch"])[ts.epoch]
sha = hashlib.sha256((ad / "adapter_model.safetensors").read_bytes()).hexdigest()
(tm / "cau_moi").mkdir(exist_ok=True)

viec = []
for p in ts.du_lieu:
    cau = ca.rows(p)
    f = tm / "cau_moi" / f"{p.stem}_epoch{ts.epoch}.jsonl"
    xong = ca.rows(f) if f.exists() else []
    if any(d["id"] != c["id"] or d["input"] != c["input"] or d["adapter"] != sha for d, c in zip(xong, cau)):
        raise SystemExit(f"{f.name} thuộc bộ câu hoặc adapter khác. Đổi tên tệp cũ rồi chạy lại.")
    viec.append((f, cau[len(xong):]))
if any(c for _, c in viec):
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    torch, tok, model, ban = qw.nap()
    if ban != ch["base"]:
        raise SystemExit("Qwen gốc khác bản đã dùng để train.")
    from peft import PeftModel
    model = PeftModel.from_pretrained(model, ad, local_files_only=True)
    model.eval()
    for f, cau in viec:
        with f.open("a", encoding="utf-8") as w:
            for c in cau:
                t0 = time.perf_counter()
                raw, diem, so_token, cat = qw.tra_loi(torch, tok, model, c["input"])
                w.write(json.dumps(dict(id=c["id"], input=c["input"], raw=raw, label_scores=diem, tokens=so_token, at_limit=cat,
                                        seconds=time.perf_counter() - t0, prompt=ma, adapter=sha, epoch=ts.epoch), ensure_ascii=False) + "\n")
                w.flush()
                print(c["id"], json.loads(raw)["y_dinh"], f"{time.perf_counter() - t0:.1f}s", flush=True)
print("Xong")
