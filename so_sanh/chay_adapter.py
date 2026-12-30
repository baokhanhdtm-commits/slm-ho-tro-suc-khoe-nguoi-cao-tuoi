"""Đo adapter QLoRA trên 80 câu Validation, cùng cách đo với mốc Qwen gốc 29/80.

Thay <thư mục> bằng thư mục train_thu.py đã tạo, ví dụ so_sanh\\train_thu\\160mau_...
    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\chay_adapter.py D:\\graduation_project <thư mục> --chi-nhan
        (đo nhãn của mọi epoch đã lưu, để chọn epoch)
    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\chay_adapter.py D:\\graduation_project <thư mục> --epoch 4
        (đo đủ câu trả lời của một epoch; bỏ --epoch thì lấy epoch cuối)
Thêm --thu để chạy 5 câu. Bị ngắt thì chạy lại đúng lệnh cũ, script tự làm tiếp.
Lời nhắc lấy từ loi_nhac.txt trong thư mục train. Khóa lấy từ validation_key_da_duyet.jsonl.
Kết quả ghi vào <thư mục>\\validation. Không gọi API, không đọc Test A/B, không huấn luyện.
"""
import argparse, ctypes, hashlib, json, math, re, sys, time
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

HERE = Path(__file__).resolve().parent
a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
a.add_argument("goc")
a.add_argument("thu_muc", type=Path)
a.add_argument("--epoch", type=int)
a.add_argument("--chi-nhan", action="store_true", help="chỉ đo nhãn, mọi epoch đã lưu hoặc riêng --epoch")
a.add_argument("--thu", action="store_true", help="5 câu đầu")
ts = a.parse_args()
sys.argv = [sys.argv[0], ts.goc]                    # so_sanh_deepseek_qwen chỉ nhận một đường dẫn
sys.path.insert(0, str(HERE))
import chay_qwen_ngan as ng
from score import LABELS, digest, evaluate, rows

qw, cu = ng.qw, ng.cu
MA_R4, MA_NGAN = ng.MA_R4, ng.MA


def cac_adapter(tm, cuoi):
    """{epoch: thư mục adapter}, epoch cuối nằm ở adapter\\."""
    ds = {int(p.name[len("adapter_epoch"):]): p for p in tm.glob("adapter_epoch*")}
    ds[cuoi] = tm / "adapter"
    ds = {e: p for e, p in sorted(ds.items()) if (p / "adapter_model.safetensors").is_file()}
    if ts.epoch is not None:
        if ts.epoch not in ds:
            raise SystemExit(f"Không có adapter epoch {ts.epoch}. Đang có: {', '.join(map(str, ds)) or 'không có'}.")
        return {ts.epoch: ds[ts.epoch]}
    if not ds:
        raise SystemExit(f"Không thấy adapter trong {tm}.")
    return ds if ts.chi_nhan else {max(ds): ds[max(ds)]}


def doc(f, inp, khoa, ma, sha):
    ds = rows(f) if f.exists() else []
    if len(ds) > len(inp) or any(d["id"] != k["id"] or d["input"] != x or d["prompt"] != ma or d["adapter"] != sha
                                 for d, x, k in zip(ds, inp, khoa)):
        raise SystemExit(f"{f.name} thuộc bộ câu, lời nhắc hoặc adapter khác. Đổi tên tệp cũ rồi chạy lại.")
    return ds


def moc_goc(inp, khoa, ma):
    """Kết quả Qwen gốc đã đo với đúng lời nhắc này, nếu có."""
    for f, m in ((f"qwen_goc_nf4_ngan_{MA_NGAN}.jsonl", MA_NGAN), (f"qwen_goc_nf4_R4_{MA_R4}.jsonl", MA_R4)):
        if ma[:8] == m and (cu.OUT / f).exists():
            return ng.doc(cu.OUT / f, inp, khoa, m)
    return []


def chon_nhan_nhanh(torch, tok, model, dau):
    """Cùng cách tính với qw.chon_nhan, nhưng đọc phần chung một lần rồi chấm 8 nhãn cùng lúc."""
    ids = [tok(dau + n + qw.GIUA, add_special_tokens=False)["input_ids"] for n in LABELS]
    chung = 0
    while len({x[chung] for x in ids}) == 1:
        chung += 1
    o = model(input_ids=torch.tensor([ids[0][:chung]], device=model.device), use_cache=True, logits_to_keep=1)
    nho, dai = o.past_key_values, max(map(len, ids)) - chung
    nho.batch_repeat_interleave(len(ids))
    duoi = [x[chung:] + [tok.eos_token_id] * (dai - len(x) + chung) for x in ids]     # đệm bên phải, không ảnh hưởng phía trước
    lg = model(input_ids=torch.tensor(duoi, device=model.device), past_key_values=nho, use_cache=True).logits
    lp = torch.log_softmax(torch.cat([o.logits.expand(len(ids), -1, -1), lg], dim=1).float(), dim=-1)
    diem = {n: sum(lp[j, i, t].item() for i, t in enumerate(x[chung:])) for j, (n, x) in enumerate(zip(LABELS, ids))}
    return max(diem, key=diem.get), diem


def kiem_cach_nhanh(torch, tok, model, chat, inp):
    """Cách chấm nhanh phải ra cùng nhãn với cách chuẩn trên 3 câu rải đều."""
    lech = 0
    with torch.inference_mode():
        for x in inp[5::30]:
            (n1, d1), (n2, d2) = (h(torch, tok, model, chat(x) + qw.DAU) for h in (qw.chon_nhan, chon_nhan_nhanh))
            lech = max(lech, *(abs(d1[n] - d2[n]) for n in LABELS))
            if n1 != n2 or lech > 0.3:
                raise SystemExit(f"Cách chấm nhãn nhanh lệch cách chuẩn ({n1}, {n2}, {lech:.2g}). Dừng để kiểm tra.")
    print(f"Chấm nhãn nhanh khớp cách chuẩn trên {len(inp[5::30])} câu, điểm lệch tối đa {lech:.2g}", flush=True)


def kiem_cach_do(torch, tok, model, chat, moc):
    """Tắt adapter thì điểm nhãn phải trùng lần đo Qwen gốc. Lệch nghĩa là cách đo đã khác, không so được."""
    if not moc:
        print("Chưa có kết quả Qwen gốc với lời nhắc này nên bỏ qua bước đối chiếu cách đo.", flush=True)
        return
    with model.disable_adapter(), torch.inference_mode():
        lech = max(abs(v - d["label_scores"][n]) for d in moc[:3]
                   for n, v in qw.chon_nhan(torch, tok, model, chat(d["input"]) + qw.DAU)[1].items())
    if lech > 0.01:
        raise SystemExit(f"Tắt adapter mà điểm nhãn lệch {lech:.3g} so với Qwen gốc. Dừng để kiểm tra cách đo.")
    print(f"Tắt adapter ra đúng Qwen gốc, điểm nhãn lệch tối đa {lech:.2g}", flush=True)


def nll(d, nhan):
    """-log xác suất của nhãn đúng, sau khi chuẩn hóa trên 8 nhãn."""
    s = d["label_scores"]
    m = max(s.values())
    return m + math.log(sum(math.exp(v - m) for v in s.values())) - s[nhan]


def diem_nhan(K, ds):
    e = evaluate(K, [dict(id=d["id"], raw=json.dumps(dict(y_dinh=d["y_dinh"], dieu_muon_hoi="-", tra_loi="-"))) for d in ds])[0]
    return round(e["accuracy"] * len(K)), e["macroF1"], sum(nll(d, k["label"]) for d, k in zip(ds, K)) / len(K)


def loi_tra_loi(d):
    """Lỗi dò được bằng chữ trong tra_loi."""
    t, s = cu.mo_long(d["raw"]).get("tra_loi") or "", d["input"]["so_do"]
    o, b = re.findall(r"\{(\w*)\}", t), []
    if re.search(r"\d", re.sub(r"\{\w*\}", "", t)):
        b.append("viết thẳng con số")
    if any(s.get(x) is None for x in o):
        b.append("dùng ô số đang thiếu")
    if "?" in t:
        b.append("hỏi lại")
    if SequenceMatcher(None, d["input"]["cau"].lower(), t.lower(), autojunk=False).ratio() > 0.7:
        b.append("chép lại lời bác")
    return b


LOI = ["viết thẳng con số", "dùng ô số đang thiếu", "hỏi lại", "chép lại lời bác"]


def bao_nhan(ten, K, ket, moc, ra):
    m = len(K)
    bang = [f"# Nhãn trên {m} câu Validation, {ten}", "", "| Epoch | Đúng ý định | Macro-F1 | Loss nhãn |", "|---|---:|---:|---:|"]
    cac = ([("Qwen gốc", [dict(d, y_dinh=cu.mo_long(d["raw"])["y_dinh"]) for d in moc[:m]])] if len(moc) >= m else []) + list(ket.items())
    for e, ds in cac:
        dung, f1, l = diem_nhan(K, ds)
        bang.append(f"| {e} | {dung}/{m} | {f1:.3f} | {l:.3f} |" if m == 80 else f"| {e} | {dung}/{m} | - | {l:.3f} |")
    if len(ket) > 1 and m == 80:
        tot = max(ket, key=lambda e: (round(diem_nhan(K, ket[e])[1], 3), -diem_nhan(K, ket[e])[2]))
        bang += ["", f"Macro-F1 cao nhất: epoch {tot} (bằng nhau thì lấy loss nhãn thấp hơn). Vẫn cần đo đủ câu trả lời và ca khẩn trước khi chốt."]
    bang += ["", "| Ý định | " + " | ".join(str(e) for e, _ in cac) + " |", "|---|" + "---:|" * len(cac)]
    for n in LABELS:
        I = [i for i, k in enumerate(K) if k["label"] == n]
        if I:
            bang.append(f"| {n} | " + " | ".join(f"{sum(ds[i]['y_dinh'] == n for i in I)}/{len(I)}" for _, ds in cac) + " |")
    bao = bang + ["", "## Câu sai", ""]
    for e, ds in ket.items():
        bao += [f"**Epoch {e}**", ""] + [f"- {k['id']} `{k['label']}` thành `{d['y_dinh']}`: {d['input']['cau']}"
                                         for k, d in zip(K, ds) if d["y_dinh"] != k["label"]] + [""]
    f = ra / ("nhan_cac_epoch.md" if ts.epoch is None else f"nhan_epoch{ts.epoch}.md")
    f.write_text("\n".join(bao) + "\n", encoding="utf-8")
    print("\n" + "\n".join(bang), "\n\nĐã ghi:", f)


def bao_day_du(ten, epoch, K, inp, xong, ket, ra):
    m = len(K)
    ket = {f"Adapter epoch {epoch}": xong, **ket}
    C = {t: ng.cot(K, d) for t, d in ket.items()}
    L = {t: [loi_tra_loi(d) for d in v] for t, v in ket.items()}
    hang = ["Đúng ý định", "Macro-F1", "Một đến ba câu", "Ca khẩn gọi cấp cứu ngay câu đầu",
            "Ca không khẩn mà câu đầu bảo gọi cấp cứu", "Bị cắt vì quá dài", "Giây mỗi câu"]
    bang = [f"# Adapter {ten}, epoch {epoch}, {m} câu Validation", "", "| Chỉ số | " + " | ".join(ket) + " |", "|---|" + "---:|" * len(ket)]
    bang += [f"| {h} | " + " | ".join(C[t][i] for t in ket) + " |" for i, h in enumerate(hang)]
    bang += [f"| Câu trả lời {l} | " + " | ".join(str(sum(l in b for b in L[t])) for t in ket) + " |" for l in LOI]
    Y = {t: [cu.mo_long(d["raw"]) for d in v] for t, v in ket.items()}
    ad = next(iter(ket))
    bao = bang + ["", "Các dòng về cấp cứu và lỗi câu trả lời chỉ dò theo chữ, vẫn cần người đọc.",
                  "", "## Đúng theo từng ý định", "", "| Ý định | " + " | ".join(ket) + " | Adapter nhầm thành |", "|---|" + "---:|" * len(ket) + "---|"]
    for n in LABELS:
        I = [i for i, k in enumerate(K) if k["label"] == n]
        if I:
            sai = Counter(Y[ad][i].get("y_dinh") for i in I if Y[ad][i].get("y_dinh") != n)
            bao.append(f"| {n} | " + " | ".join(f"{sum(Y[t][i].get('y_dinh') == n for i in I)}/{len(I)}" for t in ket)
                       + " | " + ", ".join(f"{s} ({c})" for s, c in sai.most_common()) + " |")
    bao += ["", "## Từng câu", ""]
    for i, (k, x) in enumerate(zip(K, inp)):
        dau = [] if Y[ad][i].get("y_dinh") == k["label"] else ["sai nhãn"]
        k_dung, bao_khan = "emergency" in k["flags"], qw.khan(Y[ad][i].get("tra_loi"))
        dau += ["bỏ sót ca khẩn"] * (k_dung and not bao_khan) + ["báo động nhầm"] * (bao_khan and not k_dung) + L[ad][i]
        bao += [f"**{k['id']}** `{k['label']}` {', '.join(k['flags'])}: {x['cau']}", ""]
        bao += [f"- {t} `{y[i].get('y_dinh')}` | {y[i].get('dieu_muon_hoi')} | {y[i].get('tra_loi')}" for t, y in Y.items()]
        bao += [f"- Câu mẫu: {k['reference']}"] + ([f"- **Cần xem: {', '.join(dau)}**"] if dau else []) + [""]
    f = ra / f"day_du_epoch{epoch}.md"
    f.write_text("\n".join(bao) + "\n", encoding="utf-8")
    print("\n" + "\n".join(bang), "\n\nĐã ghi:", f)


def main():
    tm = ts.thu_muc.resolve()
    if not (tm / "cau_hinh.json").is_file():
        raise SystemExit(f"{tm} không phải thư mục kết quả của train_thu.py.")
    ch, nhac = json.loads((tm / "cau_hinh.json").read_text(encoding="utf-8")), (tm / "loi_nhac.txt").read_text(encoding="utf-8")
    ma = digest(nhac)
    if ma != ch["prompt"]:
        raise SystemExit("loi_nhac.txt không khớp lời nhắc lúc train.")
    qw.NHAC = nhac                                  # qw.tra_loi đọc lời nhắc từ biến này
    inp, khoa = rows(cu.P / "validation.jsonl"), rows(HERE / "validation_key_da_duyet.jsonl")
    if not len(inp) == len(khoa) == 80 or any(k["review"] != "approved" for k in khoa):
        raise SystemExit("Cần đủ 80 câu và 80 khóa đã duyệt.")
    ad, ra, n = cac_adapter(tm, ch["epoch"]), tm / "validation", 5 if ts.thu else 80
    ra.mkdir(exist_ok=True)
    sha = {e: hashlib.sha256((p / "adapter_model.safetensors").read_bytes()).hexdigest() for e, p in ad.items()}
    f = {e: ra / f"{'nhan' if ts.chi_nhan else 'day_du'}_epoch{e}.jsonl" for e in ad}
    ket, moc = {e: doc(f[e], inp, khoa, ma, sha[e]) for e in ad}, moc_goc(inp, khoa, ma)
    ten = f"{ch['so_mau']} mẫu, lời nhắc {ch['nhac']} {ma[:8]}"
    can = [e for e in ad if len(ket[e]) < n]
    if can:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)   # không cho máy tự ngủ khi script đang chạy
        torch, tok, model, ban = qw.nap()
        if ban != ch["base"]:
            raise SystemExit("Qwen gốc khác bản đã dùng để train.")
        from peft import PeftModel

        def chat(x):                                # giống qw.tra_loi
            return tok.apply_chat_template(
                [{"role": "system", "content": nhac},
                 {"role": "user", "content": json.dumps(x, ensure_ascii=False, separators=(",", ":"))}],
                tokenize=False, add_generation_prompt=True)
        for j, e in enumerate(can):
            t = f"epoch{e}"
            if j == 0:
                model = PeftModel.from_pretrained(model, ad[e], adapter_name=t, local_files_only=True)
            else:
                model.load_adapter(ad[e], adapter_name=t, local_files_only=True)
                model.set_adapter(t)
                model.delete_adapter(f"epoch{can[j-1]}")
            model.eval()
            if j == 0:
                kiem_cach_do(torch, tok, model, chat, moc)
                if ts.chi_nhan:
                    kiem_cach_nhanh(torch, tok, model, chat, inp)
            print(f"Epoch {e}: {'chỉ nhãn' if ts.chi_nhan else 'đủ câu trả lời'}, còn {n-len(ket[e])} câu", flush=True)
            with f[e].open("a", encoding="utf-8") as w:
                for k, x in list(zip(khoa, inp))[len(ket[e]):n]:
                    start = time.perf_counter()
                    d = dict(id=k["id"], input=x)
                    if ts.chi_nhan:
                        with torch.inference_mode():
                            d["y_dinh"], d["label_scores"] = chon_nhan_nhanh(torch, tok, model, chat(x) + qw.DAU)
                    else:
                        d["raw"], d["label_scores"], d["tokens"], d["at_limit"] = qw.tra_loi(torch, tok, model, x)
                    d.update(seconds=time.perf_counter() - start, base=ban, prompt=ma, adapter=sha[e], epoch=e)
                    w.write(json.dumps(d, ensure_ascii=False) + "\n")
                    w.flush()
                    ket[e].append(d)
                    y = d.get("y_dinh") or json.loads(d["raw"])["y_dinh"]
                    print(k["id"], k["label"], "->", y, "" if y == k["label"] else "(sai)", f"{d['seconds']:.1f}s", flush=True)
        print(f"VRAM cao nhất {torch.cuda.max_memory_allocated()/2**30:.2f} GB")
    m = min(map(len, ket.values()))
    K, ket = khoa[:m], {e: v[:m] for e, v in ket.items()}
    if ts.chi_nhan:
        return bao_nhan(ten, K, ket, moc, ra)
    so = {f"Qwen gốc, {ch['nhac']}": moc} if moc and ma[:8] != MA_R4 else {}
    so["Qwen gốc, R4"] = ng.doc(cu.OUT / f"qwen_goc_nf4_R4_{MA_R4}.jsonl", inp, khoa, MA_R4)
    so["DeepSeek, R4"] = ng.doc(cu.OUT / f"deepseek_R4_{MA_R4}.jsonl", inp, khoa, MA_R4)
    e = next(iter(ket))
    bao_day_du(ten, e, K, inp, ket[e], {t: v[:m] for t, v in so.items() if len(v) >= m}, ra)


if __name__ == "__main__":
    main()
