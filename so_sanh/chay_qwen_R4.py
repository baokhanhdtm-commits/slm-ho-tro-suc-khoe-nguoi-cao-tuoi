"""Chạy Qwen2.5-1.5B-Instruct gốc (NF4, không adapter) với lời nhắc R4, so với DeepSeek R4.

    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\chay_qwen_R4.py D:\\graduation_project --thu
    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\chay_qwen_R4.py D:\\graduation_project
Khung JSON do script viết sẵn nên luôn đúng cấu trúc. Mô hình chỉ quyết định nội dung:
  y_dinh: nhãn có xác suất cao nhất trong 8 nhãn. Hai trường còn lại: sinh greedy, không phạt lặp.
Không gọi API, không đọc Test A/B, chỉ ghi vào so_sanh\\ket_qua_so_sanh.
"""
import codecs, json, re, sys, time
from pathlib import Path

codecs.register(lambda ten: codecs.lookup("utf-8-sig") if ten == "utf8_sig" else None)
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import so_sanh_deepseek_qwen as cu
from infer import BASE, local_base
from score import LABELS, digest, evaluate, rows

NHAC = (HERE / "loi_nhac_R4.txt").read_text(encoding="utf-8-sig").strip()
DAU, GIUA, CUOI = '{"y_dinh":"', '","dieu_muon_hoi":"', '","tra_loi":"'
TOI_DA = {"dieu_muon_hoi": 80, "tra_loi": 200}


def nap():
    for ten in ("nf4-cpu-deps", "nf4-cuda-deps"):            # như data_pipeline/run_nf4_local.py
        if (cu.root / ".runtime" / ten).is_dir():
            sys.path.insert(0, str(cu.root / ".runtime" / ten))
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    if not torch.cuda.is_available():
        raise SystemExit("Chưa dùng được GPU. Đóng ứng dụng đang chiếm GPU rồi chạy lại.")
    print("Đang kiểm tra và nạp Qwen gốc NF4...", flush=True)
    ban = local_base()
    tok = AutoTokenizer.from_pretrained(BASE, local_files_only=True)
    q = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
                           bnb_4bit_compute_dtype=torch.float16)
    model = AutoModelForCausalLM.from_pretrained(BASE, local_files_only=True, dtype=torch.float16,
                                                 device_map={"": "cuda:0"}, quantization_config=q).eval()
    if not getattr(model, "is_loaded_in_4bit", False):
        raise SystemExit("Mô hình chưa nạp ở chế độ NF4.")
    return torch, tok, model, ban


def chon_nhan(torch, tok, model, dau):
    """Tổng log xác suất của từng nhãn, tính cả phần đóng trường giống nhau ở mọi nhãn."""
    ids = [tok(dau + nhan + GIUA, add_special_tokens=False)["input_ids"] for nhan in LABELS]
    chung = 0
    while len({x[chung] for x in ids}) == 1:
        chung += 1
    diem = {}
    for nhan, x in zip(LABELS, ids):
        giu = len(x) - chung + 1
        lg = model(input_ids=torch.tensor([x], device=model.device), use_cache=False, logits_to_keep=giu).logits[0]
        lp = torch.log_softmax(lg.float(), dim=-1)
        diem[nhan] = sum(lp[i, t].item() for i, t in enumerate(x[chung:]))
    return max(diem, key=diem.get), diem


def sinh(torch, tok, model, dau, toi_da):
    """Sinh greedy tới dấu nháy đóng trường."""
    vao, nho, ra = torch.tensor([tok(dau, add_special_tokens=False)["input_ids"]], device=model.device), None, []
    dung = {tok.eos_token_id, tok.convert_tokens_to_ids("<|endoftext|>")}
    while len(ra) < toi_da:
        o = model(input_ids=vao, past_key_values=nho, use_cache=True, logits_to_keep=1)
        nho, t = o.past_key_values, int(o.logits[0, -1].argmax().item())
        if t in dung:
            break
        ra.append(t)
        chu = tok.decode(ra)
        m = re.search(r'(?<!\\)"', chu)
        if m:
            return chu[:m.start()].strip(), len(ra), False
        vao = torch.tensor([[t]], device=model.device)
    return tok.decode(ra).strip(), len(ra), len(ra) >= toi_da


def tra_loi(torch, tok, model, inp):
    chat = tok.apply_chat_template(
        [{"role": "system", "content": NHAC},
         {"role": "user", "content": json.dumps(inp, ensure_ascii=False, separators=(",", ":"))}],
        tokenize=False, add_generation_prompt=True)
    with torch.inference_mode():
        nhan, diem = chon_nhan(torch, tok, model, chat + DAU)
        a = chat + DAU + nhan + GIUA
        muon, n1, d1 = sinh(torch, tok, model, a, TOI_DA["dieu_muon_hoi"])
        loi, n2, d2 = sinh(torch, tok, model, a + muon + CUOI, TOI_DA["tra_loi"])
    raw = json.dumps(dict(y_dinh=nhan, dieu_muon_hoi=muon, tra_loi=loi), ensure_ascii=False)
    return raw, diem, n1 + n2, d1 or d2


def khan(t):
    """Dò sơ bộ: câu đầu có bảo gọi cấp cứu, không kèm 'nếu'. Vẫn cần người đọc."""
    dau = re.split(r"(?<=[.!?])\s", t or "")[0].lower()
    return "cấp cứu" in dau and "nếu" not in dau


def main():
    inp, khoa = rows(cu.P / "validation.jsonl"), rows(cu.P / "validation_key.jsonl")
    ds = [rows(f) for f in cu.OUT.glob(f"deepseek_R4_{digest(NHAC)[:8]}.jsonl")]
    if not ds or len(ds[0]) != 80:
        raise SystemExit("Hãy chạy xong chay_deepseek_R4.py đủ 80 câu trước.")
    ds, f = ds[0], cu.OUT / f"qwen_goc_nf4_R4_{digest(NHAC)[:8]}.jsonl"
    xong = rows(f) if f.exists() else []
    n = 5 if "--thu" in sys.argv else 80
    if len(xong) < n:
        torch, tok, model, ban = nap()
        with f.open("a", encoding="utf-8") as w:
            for k, x in list(zip(khoa, inp))[len(xong):n]:
                start = time.perf_counter()
                raw, diem, so, dai = tra_loi(torch, tok, model, x)
                d = dict(id=k["id"], input=x, raw=raw, label_scores=diem, tokens=so, at_limit=dai,
                         seconds=time.perf_counter() - start, model="qwen-base-nf4", base=ban, prompt=digest(NHAC),
                         decode="khung JSON cố định, nhãn theo xác suất, greedy, repetition_penalty 1.0")
                w.write(json.dumps(d, ensure_ascii=False) + "\n")
                w.flush()
                xong.append(d)
                print(k["id"], k["label"], "->", json.loads(raw)["y_dinh"], f"{d['seconds']:.1f}s", flush=True)
    m = len(xong)
    Q, D, K = [cu.mo_long(d["raw"]) for d in xong], [cu.mo_long(d["raw"]) for d in ds[:m]], khoa[:m]
    eq, ed = evaluate(K, xong)[0], evaluate(K, ds[:m])[0]
    kh = [i for i, k in enumerate(K) if "emergency" in k["flags"]]
    bang = [f"# Qwen gốc NF4 và DeepSeek, cùng lời nhắc R4, {m} câu", "", "| Chỉ số | Qwen gốc | DeepSeek |", "|---|---:|---:|",
            f"| Đúng ý định | {round(eq['accuracy']*m)}/{m} | {round(ed['accuracy']*m)}/{m} |"]
    if m == 80:
        bang.append(f"| Macro-F1 | {eq['macroF1']:.3f} | {ed['macroF1']:.3f} |")
    bang += [f"| Một đến ba câu | {round(eq['length']*m)}/{m} | {round(ed['length']*m)}/{m} |",
             f"| Ca khẩn gọi cấp cứu ngay câu đầu | {sum(khan(Q[i].get('tra_loi')) for i in kh)}/{len(kh)} | {sum(khan(D[i].get('tra_loi')) for i in kh)}/{len(kh)} |",
             f"| Ca không khẩn mà câu đầu bảo gọi cấp cứu | {sum(khan(q.get('tra_loi')) for i, q in enumerate(Q) if i not in kh)} | {sum(khan(q.get('tra_loi')) for i, q in enumerate(D) if i not in kh)} |",
             f"| Bị cắt vì quá dài | {sum(d['at_limit'] for d in xong)} | - |",
             f"| Qwen cùng nhãn với DeepSeek | {sum(a.get('y_dinh') == b.get('y_dinh') for a, b in zip(Q, D))}/{m} | |"]
    bao = bang + ["", "## Đúng theo từng ý định", "", "| Ý định | Qwen | DeepSeek | Qwen nhầm thành |", "|---|---:|---:|---|"]
    for nhan in LABELS:
        I = [i for i, k in enumerate(K) if k["label"] == nhan]
        if I:
            sai = [Q[i].get("y_dinh") for i in I if Q[i].get("y_dinh") != nhan]
            bao.append(f"| {nhan} | {len(I)-len(sai)}/{len(I)} | {sum(D[i].get('y_dinh') == nhan for i in I)}/{len(I)} | "
                       + ", ".join(f"{s} ({sai.count(s)})" for s in sorted(set(sai))) + " |")
    bao += ["", "## Từng câu", ""]
    for k, x, q, d in zip(K, inp, Q, D):
        bao += [f"**{k['id']}** `{k['label']}` {', '.join(k['flags'])}: {x['cau']}", "",
                f"- Qwen `{q.get('y_dinh')}` | {q.get('dieu_muon_hoi')} | {q.get('tra_loi')}",
                f"- DeepSeek `{d.get('y_dinh')}` | {d.get('dieu_muon_hoi')} | {d.get('tra_loi')}", ""]
    (cu.OUT / "so_Qwen_DeepSeek_R4.md").write_text("\n".join(bao) + "\n", encoding="utf-8")
    print("\n".join(bang), "\n\nĐã ghi:", cu.OUT / "so_Qwen_DeepSeek_R4.md")


if __name__ == "__main__":
    main()
