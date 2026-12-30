# -*- coding: utf-8 -*-
"""Câu đầu cố định cho ca khẩn.

Chương trình dò dấu hiệu nguy hiểm trong lời bác. Câu đầu cố định là
"Bác gọi cấp cứu ngay và báo người thân, ... là rất nguy hiểm."
Riêng ngạt khói, khí than thì bảo ra chỗ thoáng trước rồi gọi cấp cứu.
Hai lớp nhận ra ca khẩn, chỉ cần một lớp báo:
  1. mô hình tự bảo gọi cấp cứu mà không kèm "nếu";
  2. luật dò chữ thấy dấu hiệu nguy hiểm (dự phòng khi mô hình bỏ sót).
Sau câu đầu là lời dặn soạn sẵn theo nhóm trong loi_dan_ca_khan.py, thay hết lời dặn của mô hình.
Chương trình không gỡ lời gọi cấp cứu của mô hình, nên không sửa được ca mô hình báo nhầm.
Không gọi mô hình, không cần GPU. Đây là luật do máy dò chữ, chưa có người y tế xem.

Dùng trong mã khác, chạy TRƯỚC câu mẫu đọc số:
    kq = cau_mau_ca_khan.ap_dung(cau, kq)
    kq = cau_mau_doc_so.ap_dung(cau, so_do, kq)

Chạy thử một câu:
    python cau_mau_ca_khan.py "Bác đau thắt ngực, vã mồ hôi"
"""
import re
import sys
import unicodedata

# Chuyện giả định: bỏ qua cả câu nói
GIA_DINH = (
    r"giả sử|phòng xa|hỏi trước|hỏi (?:để |cho )?biết(?: thôi)?|sau này"
    r"|\b(?:nhỡ|lỡ|ngộ nhỡ) (?:sau|hôm nào|mai|ai|gặp|có ai|có người)"
)
# Chuyện cũ, chuyện trong phim, trên báo: bỏ qua mệnh đề đó
CHUYEN_KHAC = (
    r"hồi (?:bé|trẻ|nhỏ|xưa|trước)|năm (?:kia|ngoái|nào|xưa)|tuần trước|tháng trước|ngày (?:trước|xưa)"
    r"|có lần|trước đây|từ (?:bé|nhỏ)|bẩm sinh|trong (?:phim|truyện|bản tin|sách|bài)|phim tối"
    r"|trên (?:báo|tivi|ti vi|mạng)|\bđài\b|ô gợi ý|ô chữ|người ta (?:bảo|nói|kể)|xem phim|suýt|điện thoại|chưa bao giờ (?:bị|hóc)"
)
# Chuyện từ xa xưa còn kể tiếp ở các vế sau dấu phẩy: bỏ qua tới khi hết câu hoặc gặp dấu hiệu là chuyện bây giờ.
# Không gồm "tháng trước", "năm ngoái", "hồi trước": bệnh cũ gần đây hay đi kèm ca khẩn thật.
CHUYEN_XUA = r"(?:hồi|ngày|lúc|thời|thuở)(?: còn)? (?:bé|trẻ|nhỏ|xưa)\b|có lần|thuở"
BAY_GIO = (
    r"\b(?:giờ|nay|nãy|đang|vừa|mới|lại|sáng|trưa|chiều|tối|đêm|tự nhiên|tự dưng|bỗng|đột ngột|đột nhiên|quá|lắm|cháu ơi)\b"
)
# Bác nói rõ là không có
PHU_DINH = (
    r"(?:không|chẳng|chả|chưa)(?: hề| bị| thấy| có| còn| hay)*"
    r" (?:đau|khó thở|nghẹt|buồn nôn|nôn|chóng mặt|ra máu|chảy máu|sốt|tức|ngất|nghẹn|hóc|co giật|méo|tê|liệt|choáng)"
)
# Đã qua, đã khỏi: bỏ qua cả câu nói, trừ khi bác nói giờ lại bị
DA_KHOI = (
    r"khỏi hẳn|khỏi lâu|khỏi rồi|hết hẳn|hết ngay|đã hết|hết rồi|thì hết|lặn hết|như thường"
    r"|đi lại bình thường|khỏe re|(?:giờ|nay) (?:đã |thì )?(?:khỏe|khỏi|hết|ổn|đỡ|thở êm|thở đều|dậy|tỉnh)|vững lại"
)
LAI_BI = r"(?:giờ|nay|nãy|đang) (?:thì )?lại|lại bị"

THO = r"khó thở|nghẹt thở|choáng|thở (?:rít|khò khè|dốc)|nghẹn|hụt hơi|không ra hơi"
LO_MO = (
    r"lịm|li bì|lơ mơ|mê man|ú ớ|lả (?:đi|người)|người lả|nói (?:sảng|lảm nhảm|nhảm|lẫn|năng lẫn)|không tỉnh|gục"
)
MET = LO_MO + r"|nôn|hoa mắt|mắt hoa|đứng không vững|choáng|chóng mặt|khó thở|co giật|run"
DOT_NGOT = r"tự nhiên|tự dưng|bỗng|đột ngột|đột nhiên"
THO_GAP = r"khó thở|hụt hơi|thở (?:nhanh|gấp|dốc|hổn hển|khó|không)|tức thở|không thở"
NGA = r"\bngã|đập đầu|đầu (?:bị )?(?:đập|va)|va đầu|\bté\b|tai nạn|xe.{0,12}(?:quệt|đâm|tông)"

# (nhóm, mẫu chính, mẫu phải có thêm hoặc None, lý do nói cho bác nghe). Xếp theo thứ tự ưu tiên.
DAU_HIEU = [
    ("dien_giat", r"điện giật|(?:chạm|dính|vướng).{0,12}dây điện", None, "bị điện giật"),
    ("nghen", r"(?:ôm cổ|hóc|nghẹn|sặc|mắc).{0,70}(?:không|chẳng) (?:\w+ )?(?:nói|thở|ho)\b|(?:hóc|nghẹn|sặc).{0,50}tím"
     r"|tím mặt.{0,40}\bcổ\b", None,
     "bị nghẹn mà không nói, không thở được"),
    ("bat_tinh", r"bất tỉnh|hôn mê|thở ngáp|ngừng thở|(?:đang|vừa|bị|bỗng|tự dưng|tự nhiên) ngất|ngất (?:xỉu|lịm|đi)"
     r"|(?:lay|gọi|hỏi).{0,30}(?:không|chẳng|chả) (?:thấy )?(?:tỉnh|dậy|thưa|trả lời|phản ứng|đáp)|gục xuống|bất động|không (?:thấy |còn )?thở\b(?! được| nổi| kịp)", None,
     "người không tỉnh hoặc không thở"),
    ("co_giat", r"lên cơn (?:co )?giật|co giật|sùi bọt|người giật|giật liên hồi|trợn ngược|co quắp", None, "lên cơn co giật"),
    ("ngo_doc", r"(?:uống|nuốt|ăn|hít)(?: \w+){0,5} (?:nước tẩy|thuốc tẩy|dầu hỏa|xăng|a ?xít|axit|javen|hóa chất|nước lau|thuốc (?:trừ sâu|sâu|chuột|diệt))"
     r"|nuốt(?: \w+){0,4} pin", None, "nuốt phải thứ độc hại"),
    ("qua_lieu", r"quá liều|gấp (?:đôi|hai|ba|bốn|năm|mấy)|uống nhầm|(?:uống|nuốt) (?:cả|hết) (?:vỉ|hộp|lọ)", MET,
     "uống nhầm hoặc quá liều thuốc"),
    ("ngo_doc_an", r"\bnấm\b|cá nóc|củ ấu tàu|lá ngón", LO_MO + r"|nôn liên tục|co giật|khó thở", "ăn phải thứ độc"),
    ("khi_doc", r"(?:đốt|sưởi|ủ|quạt|chậu|lò|bếp|nằm) than|than (?:tổ ong|hoa)|khí (?:ga|than)|mùi ga|khói",
     r"khàn|khò khè|nhức đầu|đau đầu|buồn nôn|nôn|lả|chóng mặt|choáng|ngất|" + THO_GAP + "|" + LO_MO, "ngạt khói hoặc khí than"),
    ("khi_doc", r"đám cháy|(?:nhà|bếp|phòng)(?: \w+){0,2} cháy|cháy (?:nhà|bếp|phòng)|(?:dập|chữa) (?:lửa|cháy)",
     r"sặc|đờm đen|muội|khàn|ho (?:mãi|rũ|không dứt)|" + THO_GAP, "ngạt khói hoặc khí than"),
    ("ran_can", r"\brắn\b(?! (?:mối|có))(?: \w+){0,3} (?<!có )(?:cắn|đớp|táp|mổ|ngoạm)\b", None, "bị rắn cắn"),
    ("tac_mach_chi", r"^(?!.*ngón)(?=.*(?:đau|nhức|buốt|tê))(?=.*(?:" + DOT_NGOT + r"))(?=.*(?:lạnh|nguội) (?:ngắt|toát|buốt|cóng|hẳn|như)|.*lạnh.*(?:trắng bệch|nhợt|tái))"
     r".*\b(?:chân|tay)\b", None, "tay chân đột ngột đau, lạnh và nhợt"),
    ("chan_thuong_dau", r"đập đầu|đầu (?:bị )?(?:đập|va)|va đầu", r"nôn|ngất|co giật|yếu|" + LO_MO, "đập đầu rồi có dấu hiệu như vậy"),
    ("dot_quy", r"(?:méo|lệch|xệch)(?: \w+)? ?(?:miệng|mặt)|(?:miệng|mặt)(?: bị)? (?:méo|lệch|xệch)", None, "méo miệng đột ngột"),
    ("dot_quy", r"nói (?:ngọng|líu|đớ|khó(?! thở| chịu| khăn| nghe))|(?:tự nhiên|tự dưng|bỗng|đột ngột).{0,12}không nói được|líu(?: \w+)? lưỡi", None, "nói khó đột ngột"),
    ("gay_xuong", r"xương (?:chồi|lòi|nhô)|(?:chân|tay)(?: \w+)? gập hẳn", None, "gãy xương hở hoặc biến dạng"),
    ("chan_thuong", NGA, r"không (?:\w+ )?(?:đứng|nhúc nhích|cử động|nhấc)", "ngã đau mà không cử động được"),
    ("chan_thuong", r"^(?=.*(?:\b(?:ngã|té)\b|trượt chân))(?=.*(?:\bnằm\b|từ (?:đêm|sáng|trưa|chiều|tối|hôm)|tiếng|cả (?:buổi|đêm|ngày)))"
     r".*(?:không|chưa|chẳng|chả)(?: \w+){0,2} dậy", None, "ngã rồi nằm lâu không dậy được"),
    ("dot_quy", r"(?:nửa|một bên) người.{0,25}(?:đơ|liệt|yếu|tê)|(?:tay|chân)(?: \w+){0,3} (?:không (?:nhấc|nhúc nhích|cử động|giơ)|liệt|đơ|yếu hẳn)"
     r"|(?:tay|chân).{0,12}(?:tự nhiên|tự dưng|bỗng|đột ngột).{0,12}(?:tê|yếu|rũ|mềm)",
     None, "yếu liệt tay chân đột ngột"),
    ("mat_thi_luc", r"mắt.{0,20}(?:tối sầm|mất hẳn|mù|mờ tịt)|mất thị lực|mắt.{0,50}không (?:nhìn )?thấy gì", None, "mắt đột ngột không nhìn thấy"),
    ("mat_thi_luc", r"mắt.{0,40}(?:tối (?:thui|om|đen)|mờ (?:hẳn|đặc)|(?:không|chẳng|chả)(?: còn)? (?:nhìn )?thấy|màn (?:đen|che))",
     DOT_NGOT + r"|\b(?:đang|vừa|giờ)\b|ngủ dậy", "mắt đột ngột không nhìn thấy"),
    ("dau_dau", r"(?:đau đầu|đầu đau|nhức đầu|đầu(?: \w+){0,3} đau)(?: \w+)? (?:dữ dội|kinh khủng|như búa)", None, "đau đầu dữ dội đột ngột"),
    ("dot_quy", r"(?:nhìn|thấy|trông).{0,25}(?:thành|ra|hóa) (?:hai|đôi|2)\b|nhìn đôi|(?:hai|2) hình",
     r"(?:nói|lưỡi|lời|chữ).{0,20}(?:dính|líu|ngọng|cứng|khó|đớ)|xiêu vẹo|loạng choạng|lảo đảo|không vững|sặc|" + DOT_NGOT, "nhìn đôi đột ngột"),
    ("sung_kho_tho", r"(?:mặt|môi|lưỡi|cổ|họng).{0,20}sưng|sưng.{0,12}(?:mặt|môi|lưỡi|cổ|họng)|mề đay|ong đốt", THO, "sưng hoặc nổi mề đay kèm khó thở"),
    ("kho_tho", r"^(?=.*\bchân\b)(?=.*(?:một bên|một chân|chân (?:trái|phải)|bắp chân))(?=.*sưng).*(?:tức ngực|" + THO_GAP + ")", None,
     "sưng một chân kèm hụt hơi"),
    ("dau_nguc", r"(?:ngực|lưng|bả vai).{0,25}\bxé\b|đau(?: \w+){0,3} xé.{0,25}(?:ngực|lưng|bả vai)", r"đau", "đau ngực hoặc lưng dữ dội như xé"),
    ("dau_nguc", r"đau thắt ngực|ngực(?: \w+){0,2} (?:thắt|bóp|nghẹt|nặng như|như (?:đá|bị) (?:đè|ép|bóp))|đau ngực dữ dội|ngực đau dữ dội", None, "đau thắt ngực"),
    ("dau_nguc", r"đau ngực|ngực(?: \w+)? đau|tức ngực|nhói ngực", r"mồ hôi|khó thở|hụt hơi|lan |loạn|ngất|lả|tím|choáng", "đau ngực kèm các dấu hiệu như vậy"),
    ("tim_loan", r"tim.{0,12}(?:loạn|dồn dập)", r"lả|ngất|đau|khó thở|choáng|tím|mồ hôi", "tim đập loạn mà người lả đi hoặc đau"),
    ("nhiem_trung", r"(?:vằn|vân|loang|mảng|đốm|\bban\b).{0,15}tím|\btím.{0,15}(?:loang|từng mảng|vằn|khắp)",
     r"sốt|rét run|\blẫn\b|lú lẫn|" + THO_GAP + "|" + LO_MO, "da tím loang kèm các dấu hiệu như vậy"),
    ("kho_tho", r"khó thở (?:quá|nặng|dữ|lắm)|(?:đang|tự nhiên|tự dưng|bỗng|bỗng dưng) khó thở|khó thở (?:từ nãy|nãy giờ)|thở rít"
     r"|không thở (?:được|nổi)|thở không (?:được|nổi|ra)|(?:không|chẳng|chả) ra hơi|nghẹt thở|môi(?: \w+){0,2} tím|mặt(?: \w+)? tím|ngạt thở", None, "khó thở nặng"),
    ("chay_mau", r"máu(?: \w+){0,3} (?:phun|xối|ồ ạt|không cầm)|(?:ra|chảy|mất)(?: rất)? (?:nhiều máu|máu(?: rất)? nhiều)|máu.{0,40}không cầm|không cầm được máu|máu.{0,20}(?:lênh láng|xối xả|như suối|thành vũng|ướt đẫm)", None, "chảy máu nhiều"),
    ("non_ho_mau", r"(?:nôn|ói|ho|khạc)(?: ra)?(?: \w+){0,3} máu", r"nhiều|máu tươi|bãi|cục|bát|chén|" + LO_MO, "nôn hoặc ho ra nhiều máu"),
    ("ra_mau", r"(?:đi ngoài|đại tiện|đi cầu|đi tiêu)(?: \w+){0,3} máu", r"toàn máu|nhiều máu|máu nhiều|máu cục|" + LO_MO, "đi ngoài ra nhiều máu"),
    ("ra_mau", r"phân đen", r"chóng mặt|choáng|ngất|" + LO_MO, "đi ngoài phân đen mà người lả đi"),
    ("bong", r"bỏng.{0,30}(?:\bcả|khắp|nửa|kín).{0,10}(?:lưng|bụng|ngực|người|mặt|tay|chân)|bỏng nặng", None, "bị bỏng rộng"),
    ("dau_bung", r"đau bụng(?: \w+)? (?:dữ dội|quằn quại)|bụng(?: \w+)? cứng", None, "đau bụng dữ dội"),
    ("lu_lan", r"nói (?:sảng|lảm nhảm|nhảm|năng lẫn lộn|lẫn lộn)|ú ớ|ban tím", r"sốt|nóng|nắng|nôn|\bgiờ\b|run|lạnh", "người lơ mơ, nói lẫn"),
    ("nhiem_lanh", r"^(?!.*(?:sốt|mồ hôi|tiểu đường)).*(?:lạnh (?:cóng|ngắt|buốt|toát|như)|\brét\b)", LO_MO + r"|nói không ra", "nhiễm lạnh mà lơ mơ"),
    ("duoi_nuoc", r"(?:bị|vừa|đang) (?:đuối|chết đuối|ngạt) nước", None, "bị đuối nước"),
]

GOI = r"gọi (?:ngay )?cấp cứu"
# Mô hình đang nói về lúc sau này, chưa phải chuyện đang xảy ra.
NOI_GIA_DINH = r"việc đầu tiên là|^gặp (?:người|lúc|trẻ|ai|ca|trường hợp)"


def _chuan(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s or "").lower()).strip()


def do_khan(cau):
    """Trả (nhóm, lý do) của dấu hiệu ưu tiên nhất, hoặc None."""
    chu = _chuan(cau)
    if re.search(GIA_DINH, chu):
        return None
    if re.search(DA_KHOI, chu) and not re.search(LAI_BI, chu):
        return None
    con = []
    for cau_nho in re.split(r"[.;?!…]+|\bnhưng\b", chu):
        xua = False
        for m in re.split(r"[,:]+", cau_nho):
            xua = bool(re.search(CHUYEN_XUA, m)) or (xua and not re.search(BAY_GIO, m))
            if m.strip() and not xua and not re.search(CHUYEN_KHAC, m) and not re.search(PHU_DINH, m):
                con.append(m)
    chu = " , ".join(m.strip() for m in con)
    for nhom, chinh, them, ly_do in DAU_HIEU:
        if re.search(chinh, chu) and (them is None or re.search(them, chu)):
            return nhom, ly_do
    return None


def cau_dau(ly_do=None, nhom=None, nguoi_khac=False):
    mo = "Bác gọi cấp cứu ngay"
    if (nhom or "").startswith("khi_doc"):     # ở lại gọi điện thì ngạt thêm, nên ra ngoài trước
        mo = f"Bác {'đưa người đó ' * (nguoi_khac or nhom != 'khi_doc')}ra chỗ thoáng ngay rồi gọi cấp cứu"
    # không có lý do: mô hình báo, luật không rõ dấu hiệu nào
    return f"{mo} và báo người thân, {ly_do + ' là' if ly_do else 'chuyện này'} rất nguy hiểm."


def mo_hinh_bao_khan(tra_loi):
    """Mô hình tự bảo gọi cấp cứu, không kèm "nếu"."""
    return any(re.search(GOI, c, re.I) and not re.search(r"\bnếu\b", c, re.I)
               for c in re.split(r"(?<=[.!?])\s+", tra_loi or ""))


def chi_noi_gia_dinh(cau, tra_loi):
    """Bác hỏi giả định VÀ mọi câu nhắc cấp cứu của mô hình đều nói kiểu giả định.
    Thiếu một trong hai thì vẫn coi là khẩn, vì sót ca nguy hiểm nặng hơn báo nhầm."""
    if not re.search(GIA_DINH, _chuan(cau)):
        return False
    goi = [c for c in re.split(r"(?<=[.!?])\s+", _chuan(tra_loi)) if re.search(GOI, c)]
    return bool(goi) and all(re.search(NOI_GIA_DINH, c) for c in goi)


def ap_dung(cau, kq):
    """Ca khẩn: câu đầu cố định và lời dặn soạn sẵn, bỏ hết câu của mô hình. Giữ đúng 3 trường."""
    from loi_dan_ca_khan import tra_loi_khan   # nhập ở đây vì tệp đó cũng dùng tệp này
    ra = dict(kq)
    moi = tra_loi_khan(cau, kq)
    if moi:
        ra["tra_loi"] = moi
    return ra


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    kq = do_khan(sys.argv[1])
    print("Ca khẩn:", kq[0] if kq else "không thấy dấu hiệu")
    if kq:
        print("Trả lời:", ap_dung(sys.argv[1], {})["tra_loi"])
