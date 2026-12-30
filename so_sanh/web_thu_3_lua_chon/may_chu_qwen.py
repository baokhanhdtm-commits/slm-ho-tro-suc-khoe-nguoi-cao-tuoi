"""Nạp Qwen 1,5B một lần, trả lời bằng bản gốc hoặc bản 400 câu epoch 3 qua 127.0.0.1:8791. Do chay_web.py tự gọi."""
import json, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SS = Path(__file__).resolve().parents[1]
TM = next((SS / "train_thu").glob("400mau_35571418_*"))
sys.argv = [sys.argv[0], str(SS.parent), str(TM), "--epoch", "3"]
sys.path.insert(0, str(SS))
import chay_adapter as ca

qw = ca.qw
ch = json.loads((TM / "cau_hinh.json").read_text(encoding="utf-8"))
# Mỗi bản dùng đúng lời nhắc đã đo trong báo cáo: bản gốc có phần ví dụ, bản 400 thì không.
NHAC = {"goc": (SS / "loi_nhac_R4.txt").read_text(encoding="utf-8-sig").strip(),
        "400": (TM / "loi_nhac.txt").read_text(encoding="utf-8")}
if ca.digest(NHAC["400"]) != ch["prompt"]:
    raise SystemExit("loi_nhac.txt không khớp lời nhắc lúc train.")
torch, tok, model, ban = qw.nap()
if ban != ch["base"]:
    raise SystemExit("Qwen gốc khác bản đã dùng để train.")
from peft import PeftModel
model = PeftModel.from_pretrained(model, ca.cac_adapter(TM, ch["epoch"])[3], local_files_only=True).eval()


def tra_loi(ban, cau, so):
    t0 = time.perf_counter()
    qw.NHAC, inp = NHAC[ban], {"cau": cau, "so_do": so}
    if ban == "goc":
        with model.disable_adapter():
            raw, _, _, cat = qw.tra_loi(torch, tok, model, inp)
    else:
        raw, _, _, cat = qw.tra_loi(torch, tok, model, inp)
    return dict(json.loads(raw), bi_cat=cat, giay=round(time.perf_counter() - t0, 1))


class H(BaseHTTPRequestHandler):
    def _gui(self, ma, d):
        b = json.dumps(d, ensure_ascii=False).encode()
        self.send_response(ma); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        self._gui(200, {"san_sang": True})

    def do_POST(self):
        try:
            d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self._gui(200, tra_loi(d["ban"], d["cau"], d["so_do"]))
        except Exception as e:
            print("LỖI", type(e).__name__, e, flush=True)
            self._gui(500, {"loi": type(e).__name__})

    def log_message(self, *_):      # không ghi nội dung câu nói
        pass


print("Qwen gốc và Qwen 400 sẵn sàng", flush=True)
HTTPServer(("127.0.0.1", 8791), H).serve_forever()
