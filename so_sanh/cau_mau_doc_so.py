# -*- coding: utf-8 -*-
"""Chương trình tự viết câu đọc số khi mô hình chọn ý định doc_so_do.

Mô hình chỉ nhận ra ý định. Chương trình xem bác hỏi số nào, số nào đang có,
rồi điền câu mẫu. Không gọi mô hình, không cần GPU, không sửa file cũ.

Dùng trong mã khác:
    from cau_mau_doc_so import ap_dung, dien_so
    ket_qua = ap_dung(cau, so_do, ket_qua_mo_hinh)   # vẫn đúng 3 trường
    loi_doc = dien_so(ket_qua["tra_loi"], so_do)     # thay ô số bằng số thật

Chạy thử một câu:
    python cau_mau_doc_so.py "Cháu đọc mạch cho bác" 72 97 08:20
    (số nào thiếu thì ghi -)
"""
import re
import sys
import unicodedata

O_SO = ("nhip_tim", "spo2", "gio_do")

MACH = (
    r"\bmạch\b|nhịp tim|(?:mấy|bao nhiêu) nhịp|\bbpm\b|số tim|tim (?:bác )?(?:đang )?đập (?:được )?(?:mấy|bao nhiêu)"
)
O_XY = r"ô[ -]?xy|ô[ -]?xi|\boxy\b|\boxi\b|spo2|spo₂|phần trăm"
HOI_GIO = r"mấy giờ|lúc nào|khi nào|lúc mấy|giờ nào"
GIO = r"giờ đo|thời gian đo|(?:với|và|cả|kèm)(?: cả)? giờ\b"
CA_BA = r"\b(?:ba|3) (?:số|chỉ số)"
SO_KHAC = r"(?<!máy đo )(?<!thuốc )(?<!cao )(?<!bệnh )huyết áp|đường huyết|nhiệt độ|thân nhiệt|cân nặng"

# Mệnh đề nói về số bác KHÔNG cần đọc
BO_QUA = (
    r"\b(?:ghi|nhớ|biết|có|chép|xem|đọc)\b[^,]*\brồi$"
    r"|ghi nhầm|^thôi\b|thì thôi$|không phải|không hỏi|không cần|chẳng cần|khỏi cần|khỏi đọc|thì khỏi"
    r"|\bđừng\b|tự biết$"
)
LAN_CU = (
    r"hôm qua|hôm kia|hôm trước|hôm nọ|tuần trước|tháng trước|lần trước|bữa trước"
    r"|tối qua|đêm qua|lần ấy|lần đó|lần cũ|số cũ"
)
NGUOI_KHAC = (
    r"(?:mạch|nhịp tim|ô[ -]?xy|số đo|số) của (?:cả )?"
    r"(?:ông|bà|mẹ|bố|cha|con|cháu|em|anh|chị|cô|chú|thím|dì|cậu|mợ|hàng xóm|bạn)\b"
)
LAN_NAY = r"vừa đo|vừa rồi|vừa xong|lần này|mới đo|mới nhất|hôm nay|bây giờ"
DO_CHO = r"đo (?:cho|hộ|giúp) (?:ông|bà|mẹ|bố|cha|con|cháu|em|anh|chị|cô|chú|thím|dì|cậu|mợ|hàng xóm|bạn)\b"


def _chuan(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s or "").lower()).strip()


def _menh_de(cau):
    ra = []
    for m in re.split(r"[,.;:?!…]+|\bchứ\b|\bcòn\b|\bnhưng\b", _chuan(cau)):
        # "đo lúc mấy giờ và ô xy bao nhiêu" là hai câu hỏi
        ra += re.split(r"\b(?:và|với)\b", m) if re.search(HOI_GIO, m) else [m]
    return [m.strip() for m in ra if m.strip()]


def _tim_so(md):
    """Các số được nhắc trong một mệnh đề, theo thứ tự xuất hiện."""
    if re.search(HOI_GIO, md):          # "lúc lấy số ô xy là mấy giờ" chỉ hỏi giờ
        return ["gio_do"]
    vi_tri = []
    for ten, mau in (("nhip_tim", MACH), ("spo2", O_XY), ("gio_do", GIO)):
        m = re.search(mau, md)
        if m:
            sau = md[m.end():m.end() + 6]
            bac = 0 if re.match(r"\s*trước", sau) else 2 if re.match(r"\s*sau", sau) else 1
            vi_tri.append((bac, m.start(), ten))
    return [ten for _, _, ten in sorted(vi_tri)]


def phan_tich(cau):
    """Bác hỏi số nào, có hỏi lần đo cũ, số của người khác hay số máy không đo không."""
    can, bo = [], set()
    lan_cu = lan_nay = khong_doc_lan_nay = False
    khac = None
    for md in _menh_de(cau):
        so = _tim_so(md)
        if re.search(BO_QUA, md):
            bo.update(so)
            khong_doc_lan_nay |= bool(re.search(r"đừng|không lấy", md) and re.search(LAN_NAY, md))
            continue
        lan_cu |= bool(re.search(LAN_CU, md))
        lan_nay |= bool(re.search(LAN_NAY, md))
        khac = khac or re.search(SO_KHAC, md)
        can += [s for s in so if s not in can]
    chu = _chuan(cau)
    if re.search(CA_BA, chu) and not can:
        can = list(O_SO)
    if not can:
        can = [s for s in ("nhip_tim", "spo2") if s not in bo] or ["nhip_tim", "spo2"]
        chung = True
    else:
        chung = False
    return {
        "can": can,
        "chung": chung,
        "lan_cu": lan_cu and not lan_nay,
        "khong_doc_lan_nay": khong_doc_lan_nay,
        "so_khac": khac.group(0) if khac else None,
        "nguoi_khac": bool(re.search(NGUOI_KHAC, chu)) and not re.search(LAN_NAY + "|" + DO_CHO, chu),
        "do_cho_nguoi_khac": bool(re.search(DO_CHO, chu) or re.search(NGUOI_KHAC, chu)),
    }


def _cau_doc(can, co):
    """Câu đọc các số đang có và câu báo số còn thiếu."""
    dau = {"nhip_tim": "mạch của bác là {nhip_tim} nhịp/phút", "spo2": "SpO₂ ước tính của bác là {spo2}%"}
    tiep = {"nhip_tim": "mạch {nhip_tim} nhịp/phút", "spo2": "SpO₂ ước tính {spo2}%"}
    doc = [s for s in can if s in co]
    thieu = [s for s in can if s not in co]
    so = [s for s in doc if s != "gio_do"]
    ra = []
    if so:
        y = [dau[so[0]]] + [tiep[s] for s in so[1:]]
        if "gio_do" in doc:
            y = ["lúc {gio_do}"] + y if doc[0] == "gio_do" else y + ["đo lúc {gio_do}"]
        c = ", ".join(y)
        ra.append(c[0].upper() + c[1:] + " ạ.")
    elif "gio_do" in doc:
        ra.append("Lần đo này là lúc {gio_do} ạ.")
    if thieu:
        ten = {"nhip_tim": "số mạch", "spo2": "số SpO₂", "gio_do": "giờ đo"}
        if len(thieu) == len(can) and not co and len(can) > 1:
            ra.append("Cháu chưa có số đo nào của lần này để đọc cho bác ạ.")
        else:
            ra.append("Cháu chưa có " + " và ".join(ten[s] for s in thieu) + " của lần đo này ạ.")
    return " ".join(ra)


def doc_so(cau, so_do):
    """Câu đọc số, còn giữ ô {nhip_tim}, {spo2}, {gio_do}."""
    so_do = so_do or {}
    co = {s for s in O_SO if so_do.get(s) is not None}
    pt = phan_tich(cau)
    if pt["nguoi_khac"]:
        return "Cháu chưa có số đo của người khác bác ạ, cháu chỉ có số của lần đo vừa rồi."
    if pt["so_khac"] and pt["chung"]:
        return f"Cháu chưa có số {pt['so_khac']} ạ, máy này chỉ đo mạch và SpO₂."
    if pt["lan_cu"]:
        moc = "lúc {gio_do}" if "gio_do" in co else "vừa rồi"
        cau_dau = f"Cháu chưa có số của lần đo bác hỏi ạ, cháu chỉ có lần đo {moc}."
        so = [s for s in pt["can"] if s in co and s != "gio_do"]
        if pt["khong_doc_lan_nay"] or not so:
            return cau_dau
        return cau_dau + " Lần này " + _cau_doc(so, co).replace("Mạch", "mạch", 1)
    can = pt["can"]
    if pt["chung"] and co & {"nhip_tim", "spo2"} and re.search(r"số nào|có gì", _chuan(cau)):
        can = [s for s in can if s in co]      # "có số nào đọc số ấy"
    cau_ra = _cau_doc(can, co)
    if pt["do_cho_nguoi_khac"]:                # đo cho bà nhà thì không nói "mạch của bác"
        cau_ra = cau_ra.replace("ạch của bác", "ạch của lần đo này").replace("ước tính của bác", "ước tính của lần đo này")
    if pt["so_khac"]:
        cau_ra += f" Còn {pt['so_khac']} thì máy này không đo ạ."
    return cau_ra


def ap_dung(cau, so_do, kq):
    """Thay tra_loi khi ý định là doc_so_do. Ý định khác thì giữ nguyên."""
    if kq.get("y_dinh") != "doc_so_do":
        return dict(kq)
    ra = dict(kq)
    ds = [c for c in re.split(r"(?<=[.!?])\s+", kq.get("tra_loi") or "") if c]
    khan = bool(ds) and re.search(r"gọi (?:ngay )?cấp cứu", ds[0], re.I) and not re.search(r"\bnếu\b", ds[0], re.I)
    doc = doc_so(cau, so_do)
    if khan:                                   # giữ lời dặn cấp cứu của mô hình, đọc số sau
        giu = [c for c in ds if "{" not in c and "chưa có" not in c][:2]
        doc = " ".join(giu + [doc])
    ra["tra_loi"] = doc
    return ra


def dien_so(tra_loi, so_do):
    """Thay ô số bằng số thật. Báo lỗi nếu câu dùng số đang thiếu."""
    def thay(m):
        v = (so_do or {}).get(m.group(1))
        if v is None:
            raise ValueError(f"câu dùng {m.group(1)} nhưng lần đo không có số này")
        return f"{v:g}".replace(".", ",") if isinstance(v, (int, float)) else str(v)
    return re.sub(r"\{(nhip_tim|spo2|gio_do)\}", thay, tra_loi)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    doi = lambda x: None if x == "-" else float(x)
    so = {"nhip_tim": doi(sys.argv[2]), "spo2": doi(sys.argv[3]), "gio_do": None if sys.argv[4] == "-" else sys.argv[4]}
    cau_ra = doc_so(sys.argv[1], so)
    print("Câu mẫu :", cau_ra)
    print("Đọc ra  :", dien_so(cau_ra, so))
