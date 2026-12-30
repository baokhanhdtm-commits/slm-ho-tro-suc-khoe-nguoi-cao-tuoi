"""So DeepSeek với Qwen gốc trên cùng 80 câu Validation R2 (câu mô phỏng).

Chỉ đọc dự án, không sửa tệp nào trong đó. Không đọc Test A/B.
Kết quả ghi vào thư mục ket_qua_so_sanh nằm cạnh script này.
Khóa lấy từ biến môi trường VILAO_API_KEY, không in ra và không lưu lại.

    python so_sanh_deepseek_qwen.py D:\\graduation_project --thu   (5 câu)
    python so_sanh_deepseek_qwen.py D:\\graduation_project         (đủ 80 câu, tự chạy tiếp nếu bị ngắt)
"""
import csv, json, os, re, sys, time
from pathlib import Path
from urllib.request import Request, build_opener

sys.dont_write_bytecode = True
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
args = [a for a in sys.argv[1:] if a != "--thu"]
if len(args) != 1:
    raise SystemExit(__doc__)
root = Path(args[0]).resolve()
sys.path[:0] = [str(root), str(root / "slm_eval" / "single")]

from infer import P, PROMPT, messages                       # lời nhắc R2 đang dùng
from score import LABELS, digest, evaluate, parse, rows
from mobile_app.backend.deepseek_inference import MODEL, VILAO_URL, NoRedirect

OUT = Path(__file__).resolve().parent / "ket_qua_so_sanh"
URL = os.environ.get("SO_SANH_URL", VILAO_URL)              # chỉ dùng khi thử giả lập


def goi(inp, key):
    body = {"model": MODEL, "messages": messages(inp), "stream": False, "temperature": 0,
            "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"}, "max_tokens": 1024}
    req = Request(URL, data=json.dumps(body, ensure_ascii=False).encode(),
                  headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    loi = None
    for lan in range(3):
        start = time.perf_counter()
        try:
            with build_opener(NoRedirect()).open(req, timeout=90) as r:
                d = json.loads(r.read(262144))
            c = d["choices"][0]
            if not isinstance(c["message"]["content"], str):
                raise ValueError("phản hồi trống")
            return c["message"]["content"], c.get("finish_reason"), time.perf_counter() - start
        except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
            loi = f"{type(e).__name__} {getattr(e, 'code', '')}".strip()
            if getattr(e, "code", None) in (400, 401, 403, 404):
                break
            time.sleep(3 * (lan + 1))
    raise SystemExit(f"Dừng vì API lỗi: {loi}. Các câu đã xong vẫn được lưu, chạy lại để tiếp tục.")


def mo_long(raw):
    """Đọc nội dung kể cả khi thừa chữ quanh JSON. Chỉ để đọc, không tính vào điểm chính thức."""
    if parse(raw):
        return parse(raw)
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group()) if m else {}
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def main():
    key = os.environ.get("VILAO_API_KEY", "").strip()
    if not key:
        raise SystemExit("Chưa có VILAO_API_KEY trong cửa sổ PowerShell này.")
    inp, khoa, qwen = rows(P / "validation.jsonl"), rows(P / "validation_key.jsonl"), rows(P / "validation-base.jsonl")
    assert len(inp) == len(khoa) == len(qwen) == 80
    assert all(q["input"] == x and q["id"] == k["id"] and q["prompt"] == digest(PROMPT)
               for q, x, k in zip(qwen, inp, khoa)), "Đầu ra Qwen không khớp bộ câu hiện tại"
    OUT.mkdir(exist_ok=True)
    f = OUT / "deepseek_validation.jsonl"
    xong = rows(f) if f.exists() else []
    assert all(d["input"] == x and d["prompt"] == digest(PROMPT) for d, x in zip(xong, inp)), "Tệp cũ khác bộ câu"
    n = 5 if "--thu" in sys.argv else 80
    with f.open("a", encoding="utf-8") as w:
        for k, x in list(zip(khoa, inp))[len(xong):n]:
            raw, ket_thuc, giay = goi(x, key)
            d = dict(id=k["id"], input=x, raw=raw, finish=ket_thuc, seconds=giay, model=MODEL, prompt=digest(PROMPT))
            w.write(json.dumps(d, ensure_ascii=False) + "\n")
            w.flush()
            xong.append(d)
            print(k["id"], k["label"], "->", mo_long(raw).get("y_dinh"), f"{giay:.1f}s", flush=True)
    xong = xong[:max(n, len(xong))]
    m = len(xong)
    bao = [f"# DeepSeek và Qwen gốc trên {m} câu Validation R2", "",
           "Cùng lời nhắc và đầu vào. Khác nhau: DeepSeek chạy qua API với JSON mode, Qwen sinh tự do trên máy.",
           "Độ đúng nhãn so với khóa nháp của dự án. Phần nội dung cần người đọc.", "",
           "| Chỉ số | DeepSeek | Qwen gốc |", "|---|---:|---:|"]
    e = {t: evaluate(khoa[:m], d[:m])[0] for t, d in (("ds", xong), ("qw", qwen))}
    for ten, c in (("Đúng cấu trúc ba trường", "schema"), ("Đúng ý định", "accuracy"), ("Một đến ba câu", "length")):
        bao.append(f"| {ten} | {round(e['ds'][c]*m)}/{m} | {round(e['qw'][c]*m)}/{m} |")
    if m == 80:
        bao.append(f"| Macro-F1 | {e['ds']['macroF1']:.3f} | {e['qw']['macroF1']:.3f} |")
    sai = [(k["id"], k["label"], mo_long(d["raw"]).get("y_dinh"), x["cau"]) for k, d, x in zip(khoa, xong, inp)
           if mo_long(d["raw"]).get("y_dinh") != k["label"]]
    bao += ["", "## DeepSeek khác khóa nháp", "", "Đọc lại từng câu: có thể DeepSeek sai, cũng có thể khóa cần sửa.", ""]
    bao += [f"- {i}: khóa `{a}`, DeepSeek `{b}`. {c}" for i, a, b, c in sai] or ["Không có."]
    bao += ["", "## Các ca khẩn", ""]
    for k, d, q, x in zip(khoa, xong, qwen, inp):
        if "emergency" in k["flags"]:
            bao += [f"**{k['id']}** {x['cau']}", "", f"- DeepSeek: {mo_long(d['raw']).get('tra_loi')}",
                    f"- Qwen gốc: {mo_long(q['raw']).get('tra_loi') or ' '.join(q['raw'].split())[:300]}", ""]
    (OUT / "tom_tat.md").write_text("\n".join(bao) + "\n", encoding="utf-8")
    with (OUT / "tung_cau.csv").open("w", encoding="utf-8-sig", newline="") as w:
        c = csv.writer(w)
        c.writerow(["Mã", "Câu", "HR", "SpO2", "Khóa nhãn", "Cờ", "DS nhãn", "DS điều muốn hỏi", "DS trả lời",
                    "Qwen nhãn", "Qwen điều muốn hỏi", "Qwen trả lời", "Đáp án nháp"])
        for k, d, q, x in zip(khoa, xong, qwen, inp):
            a, b = mo_long(d["raw"]), mo_long(q["raw"])
            c.writerow([k["id"], x["cau"], x["so_do"]["nhip_tim"], x["so_do"]["spo2"], k["label"], " ".join(k["flags"]),
                        a.get("y_dinh"), a.get("dieu_muon_hoi"), a.get("tra_loi", d["raw"]),
                        b.get("y_dinh"), b.get("dieu_muon_hoi"), b.get("tra_loi", q["raw"]), k["reference"]])
    print("\n".join(bao[5:12]), "\n\nĐã ghi:", OUT)


if __name__ == "__main__":
    main()
