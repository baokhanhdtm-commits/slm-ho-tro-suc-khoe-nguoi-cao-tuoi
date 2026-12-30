# -*- coding: utf-8 -*-
"""Lời dặn soạn sẵn theo nhóm ca khẩn, đứng sau câu đầu cố định và thay lời dặn của mô hình.

Nội dung 32 nhóm đã đối chiếu tài liệu y tế, nguồn ghi trong phieu_y_te_tra_loi_theo_tai_lieu.docx.
Chủ đồ án duyệt ngày 29/12/2026. CHƯA CÓ NGƯỜI Y TẾ XEM.
Các nhóm khi_doc_ngat, khi_doc_ngung_tho, nhiem_lanh, nhiem_trung, tac_mach_chi thêm sau phiếu,
dùng lại hoặc ghép từ các lời dặn đã duyệt trong phiếu.
Đang được cau_mau_ca_khan.py dùng.
Mỗi nhóm có hai bản: "bac" khi chính bác bị, "nguoi_khac" khi người bên cạnh bị.

    from loi_dan_ca_khan import tra_loi_khan
    tra_loi_khan(cau, kq)      # đủ câu đầu và lời dặn, hoặc None khi không phải ca khẩn
"""
import re

from cau_mau_ca_khan import LO_MO, _chuan, cau_dau, chi_noi_gia_dinh, do_khan, mo_hinh_bao_khan

EP_TIM = "Người đó ngừng thở hoặc chỉ thở ngáp thì bác ép tim theo lời tổng đài."

LOI_DAN = {
    "ngung_tho": ("Không thở hoặc chỉ thở ngáp", None,
        "Bác bật loa ngoài, đặt người đó nằm ngửa trên nền cứng và ép tim ngay theo lời tổng đài. Bác ép liên tục cho tới khi người cấp cứu đến."),
    "duoi_nuoc_ngung_tho": ("Đuối nước, không thở",
        None,
        "Bác bật loa ngoài, thổi ngạt và ép tim ngay theo lời tổng đài, không thổi ngạt được thì chỉ ép tim. Bác đừng dốc ngược người hay ấn bụng cho ra nước."),
    "duoi_nuoc": ("Đuối nước, còn thở", None,
        "Bác đặt người đó nằm nghiêng, thay đồ ướt và giữ ấm. " + EP_TIM),
    "bat_tinh": ("Không tỉnh, còn thở", None,
        "Bác đặt người đó nằm nghiêng, không cho ăn uống gì và nhìn kỹ hơi thở. " + EP_TIM),
    "co_giat": ("Co giật", None,
        "Bác để người đó nằm nghiêng, kê đồ mềm dưới đầu và dẹp vật cứng quanh đó. Bác đừng giữ chặt tay chân, đừng cho bất cứ thứ gì vào miệng."),
    "nghen": ("Nghẹn, hóc nặng",
        "Bác cúi người về trước, ra hiệu cho người bên cạnh vỗ mạnh giữa hai bả vai.",
        "Bác để người đó cúi về trước, vỗ mạnh năm cái giữa hai bả vai, chưa ra thì ép bụng năm cái rồi lặp lại theo lời tổng đài. Trẻ dưới một tuổi và người mang thai thì ép ngực, không ép bụng."),
    "dien_giat": ("Điện giật",
        "Bác tránh xa chỗ điện, ngồi hoặc nằm yên, đừng tự đi lại.",
        "Người đó còn chạm vào điện thì bác cúp cầu dao trước, chưa cúp thì đừng đụng vào người đó. " + EP_TIM),
    "ngo_doc": ("Nuốt phải hóa chất, pin",
        "Bác nhổ hết ra, đừng móc họng cho nôn và đừng ăn uống gì, trừ khi tổng đài dặn. Bác giữ lại chai hoặc vỏ hộp để báo cho tổng đài.",
        "Bác đừng móc họng cho người đó nôn và đừng cho ăn uống gì, trừ khi tổng đài dặn. Bác giữ lại chai hoặc vỏ hộp để báo cho tổng đài."),
    "qua_lieu": ("Uống nhầm hoặc quá liều thuốc",
        "Bác đừng uống thêm gì, đừng móc họng cho nôn, nằm nghiêng và nhờ người ở bên cạnh. Bác giữ lại vỏ thuốc cho người cấp cứu xem.",
        "Bác để người đó nằm nghiêng, đừng cho uống thêm gì và đừng móc họng cho nôn. Bác giữ lại vỏ thuốc cho người cấp cứu xem."),
    "ngo_doc_an": ("Ngộ độc nấm, thức ăn",
        "Bác nằm nghiêng, không ăn uống gì thêm và đừng móc họng cho nôn. Bác giữ lại phần thức ăn còn thừa cho bác sĩ xem.",
        "Bác để người đó nằm nghiêng, không cho ăn uống gì và đừng móc họng cho nôn. Bác giữ lại phần thức ăn còn thừa cho bác sĩ xem."),
    "khi_doc": ("Ngạt khói, khí than",
        "Bác đưa cả người nhà ra cùng, đừng quay lại trong đó. Bác ngồi ở tư thế dễ thở, nới lỏng cổ áo.",
        "Bác đưa người đó ra khi lối ra còn an toàn, đừng quay lại chỗ khói. Bác để người đó ngồi ở tư thế dễ thở, nới lỏng cổ áo."),
    "khi_doc_ngat": ("Ngạt khói, khí than, không tỉnh", None,
        "Bác chỉ vào đưa người ra khi lối còn an toàn, rồi để người đó nằm nghiêng và không cho ăn uống gì. " + EP_TIM),
    "khi_doc_ngung_tho": ("Ngạt khói, khí than, không thở", None,
        "Bác chỉ vào đưa người ra khi lối còn an toàn. "
        "Bác bật loa ngoài, đặt người đó nằm ngửa trên nền cứng và ép tim liên tục theo lời tổng đài cho tới khi người cấp cứu đến."),
    "ran_can": ("Rắn cắn",
        "Bác nằm yên, đừng cử động chỗ bị cắn, tháo nhẫn hay vòng ở tay chân đó. Bác đừng rạch, đừng hút nọc và đừng buộc garô.",
        "Bác để người đó nằm yên, đừng cử động chỗ bị cắn, tháo nhẫn hay vòng ở tay chân đó. Bác đừng rạch, đừng hút nọc và đừng buộc garô."),
    "chan_thuong_dau": ("Đập đầu, ngã rồi lơ mơ hoặc bất động",
        "Bác nằm yên, giữ đầu và cổ thẳng, không ăn uống gì. Bác buồn nôn thì nhờ người bên cạnh lăn nghiêng cả người.",
        "Bác để người đó nằm yên, giữ đầu và cổ thẳng, không cho ăn uống gì. Người đó nôn hoặc thở khò khè thì bác lăn nghiêng cả người và đầu cùng lúc, ngừng thở thì ép tim theo lời tổng đài."),
    "chan_thuong": ("Ngã, không cử động được",
        "Bác nằm yên, giữ đầu và cổ thẳng, đừng gắng đứng dậy và đừng để ai kéo dậy. Bác đắp ấm và không ăn uống gì.",
        "Bác để người đó nằm yên, giữ đầu và cổ thẳng, đừng đỡ dậy, đừng xoay người. Bác đắp ấm và không cho người đó ăn uống gì."),
    "gay_xuong": ("Gãy xương hở",
        "Bác nằm yên, đừng nắn hay đụng vào chỗ gãy, không ăn uống gì. Bác che vết thương bằng vải sạch, chảy máu thì ấn quanh chỗ gãy, đừng ấn lên xương.",
        "Bác để người đó nằm yên, đừng nắn hay đụng vào chỗ gãy, không cho ăn uống gì. Bác che vết thương bằng vải sạch, chảy máu thì ấn quanh chỗ gãy, đừng ấn lên xương."),
    "dot_quy": ("Dấu hiệu đột quỵ",
        "Bác nằm yên, kê đầu hơi cao, buồn nôn thì nằm nghiêng. Bác không ăn uống, không tự uống thuốc gì và nhớ giờ bắt đầu bị để báo người cấp cứu.",
        "Bác để người đó nằm yên, kê đầu hơi cao, nôn hoặc lơ mơ thì cho nằm nghiêng. Bác không cho ăn uống hay uống thuốc gì, và nhớ giờ bắt đầu bị để báo người cấp cứu."),
    "mat_thi_luc": ("Mắt đột ngột không thấy",
        "Bác ngồi yên một chỗ, đừng tự đi lại. Bác đừng dụi mắt và đừng nhỏ thuốc gì.",
        "Bác để người đó ngồi yên một chỗ, đừng để đi lại một mình. Bác đừng nhỏ thuốc gì vào mắt."),
    "dau_dau": ("Đau đầu dữ dội đột ngột",
        "Bác nằm nghiêng, không ăn uống và không tự uống thuốc gì. Bác nhờ người ở bên cạnh.",
        "Bác để người đó nằm nghiêng, không cho ăn uống hay uống thuốc gì. Bác đừng để người đó một mình."),
    "sung_kho_tho": ("Sưng, nổi mề đay kèm khó thở",
        "Bác ngồi ở tư thế dễ thở, nới lỏng cổ áo, không ăn uống gì, đừng đứng dậy hay đi lại. Bác thấy sắp ngất thì nằm xuống, kê cao chân.",
        "Bác để người đó ngồi ở tư thế dễ thở, nới lỏng cổ áo, không cho ăn uống gì và đừng cho đứng dậy hay đi lại. Người đó sắp ngất thì cho nằm xuống, kê cao chân."),
    "dau_nguc": ("Đau thắt ngực",
        "Bác ngồi yên ở tư thế dễ chịu, nới lỏng quần áo. Bác đừng đi lại và đừng tự lái xe đến viện.",
        "Bác để người đó ngồi yên ở tư thế dễ chịu, nới lỏng quần áo và đừng cho đi lại. " + EP_TIM),
    "tim_loan": ("Tim đập loạn kèm lả, đau",
        "Bác ngồi hoặc nằm xuống chỗ an toàn, đừng đi lại. Bác nhờ người ở bên cạnh, đừng chờ đo lại.",
        "Bác để người đó ngồi hoặc nằm xuống chỗ an toàn, đừng cho đi lại. " + EP_TIM),
    "kho_tho": ("Khó thở nặng",
        "Bác ngồi thẳng hoặc hơi cúi về trước cho dễ thở, nới lỏng cổ áo, đừng nằm và đừng đi lại. Bác có bình xịt hen được kê cho mình thì dùng theo đơn trong lúc chờ.",
        "Bác để người đó ngồi thẳng hoặc hơi cúi về trước cho dễ thở, nới lỏng cổ áo, đừng bắt nằm. Người đó có bình xịt hen được kê cho mình thì bác giúp dùng theo đơn trong lúc chờ."),
    "chay_mau": ("Vết thương chảy máu nhiều",
        "Bác lấy khăn sạch ấn thật chặt lên vết thương và giữ liên tục, máu thấm thì chồng thêm khăn. Bác ngồi hoặc nằm xuống, đừng bỏ khăn ra xem.",
        "Bác lấy khăn sạch ấn thật chặt lên vết thương và giữ liên tục, máu thấm thì chồng thêm khăn. Bác để người đó nằm xuống, đừng bỏ khăn ra xem."),
    "chay_mau_san": ("Mang thai hoặc mới sinh, ra máu nhiều",
        None,
        "Bác để người đó nằm yên và giữ ấm, đang mang thai thì nằm nghiêng bên trái. Bác không cho ăn uống gì, giữ lại băng đã thấm máu cho người cấp cứu xem."),
    "non_ho_mau": ("Nôn, ho ra nhiều máu",
        "Bác ngồi cúi về trước hoặc nằm nghiêng, nhổ máu ra, đừng nuốt. Bác không ăn uống và không tự uống thuốc gì.",
        "Bác để người đó ngồi cúi về trước hoặc nằm nghiêng, nhổ máu ra. Bác không cho người đó ăn uống hay uống thuốc gì."),
    "ra_mau": ("Đi ngoài ra máu, phân đen kèm lả",
        "Bác nằm yên, không ăn uống và không tự uống thuốc gì. Bác nhờ người ở bên cạnh, đừng tự đi lại.",
        "Bác để người đó nằm yên, không cho ăn uống hay uống thuốc gì. Bác ở bên cạnh, đừng để người đó tự đi lại."),
    "bong": ("Bỏng rộng",
        "Bác xả nước mát lên chỗ bỏng khoảng hai mươi phút, đừng dùng nước đá, giữ ấm phần người còn lại. Bác phủ hờ vải sạch, đừng bôi kem đánh răng hay nước mắm.",
        "Bác xả nước mát lên chỗ bỏng khoảng hai mươi phút, đừng dùng nước đá, giữ ấm phần người còn lại. Bác phủ hờ vải sạch, đừng bôi kem đánh răng hay nước mắm."),
    "dau_bung": ("Đau bụng dữ dội",
        "Bác nằm yên ở tư thế đỡ đau, không ăn uống gì. Bác đừng chườm nóng và đừng tự uống thuốc giảm đau.",
        "Bác để người đó nằm yên ở tư thế đỡ đau, không cho ăn uống gì. Bác đừng chườm nóng và đừng cho uống thuốc giảm đau."),
    "say_nang": ("Say nắng, nóng kèm lơ mơ", None,
        "Bác đưa người đó vào chỗ mát, cởi bớt quần áo, lau nước mát khắp người và quạt liên tục. Bác để người đó nằm nghiêng, đừng cho uống gì khi chưa tỉnh táo."),
    "tieu_duong": ("Tiểu đường, lơ mơ", None,
        "Bác đừng tự tiêm thuốc, đừng đổ nước đường vào miệng khi người đó chưa tỉnh táo. Bác để người đó nằm nghiêng và báo tổng đài là người đó bị tiểu đường."),
    "lu_lan": ("Lơ mơ, nói lẫn", None,
        "Bác để người đó nằm nghiêng, không cho ăn uống gì. " + EP_TIM),
    "chung": ("Mô hình báo khẩn, luật không rõ nhóm",
        "Trong lúc chờ, bác ngồi hoặc nằm ở tư thế dễ chịu, không ăn uống gì và đừng tự đi lại. Bác làm theo lời tổng đài.",
        "Trong lúc chờ, bác ở bên cạnh người đó, không cho ăn uống gì và làm theo lời tổng đài. " + EP_TIM),
    "nhiem_lanh": ("Nhiễm lạnh, lơ mơ",
        "Bác thay đồ ướt, giữ ấm và nằm yên. Bác nhờ người ở bên cạnh.",
        "Bác đặt người đó nằm nghiêng, thay đồ ướt và giữ ấm. " + EP_TIM),
}
LOI_DAN["nhiem_trung"] = ("Da tím loang kèm thở nhanh, lú lẫn", LOI_DAN["chung"][1], LOI_DAN["lu_lan"][2])
LOI_DAN["tac_mach_chi"] = ("Tay chân đột ngột đau, lạnh, nhợt", *LOI_DAN["chung"][1:])

KHONG_THO = r"thở ngáp|ngừng thở|không (?:thấy |còn )?thở\b(?! được| nổi| kịp)"
# Chỉ xét khi ca đã được báo khẩn, để chọn lời dặn cho người ngất vì khí than, khói
KHI_DOC = (
    r"(?:đốt|sưởi|ủ|quạt|chậu|lò|bếp|nằm) than|than (?:tổ ong|hoa)|khí than|khí ga|(?:mùi|rò|xì|hở) (?:khí )?gas?\b|khói"
    r"|đám cháy|(?:nhà|bếp|phòng) (?:bị )?cháy|cháy (?:nhà|bếp|phòng)|máy phát điện|nổ máy"
)
NGAT = (
    r"(?<!chưa )(?<!không )(?<!suýt )(?<!sắp )(?<!muốn )ngất|bất tỉnh|hôn mê|mê man|li bì|\blịm|xỉu|bất động|\bgục"
    r"|không tỉnh|(?:lay|gọi|hỏi).{0,30}(?:không|chẳng|chả) (?:thấy )?(?:dậy|thưa|trả lời|phản ứng|đáp)"
)
BAC_NGAT = r"\bbác (?:(?:vừa|bị|mới|lại|tự nhiên|tự dưng|bỗng) )*(?:ngất|xỉu|lịm|gục)"
NGUOI = (
    r"\b(?:ông|bà|mẹ|bố|cha|vợ|chồng|con|thằng|đứa|cháu|em|anh|chị|cô|chú|dì|cậu|mợ|thím)"
    r" (?:nhà|ấy|cụ|bác|bé|nội|ngoại|gái|trai|dâu|rể|cháu|bạn|hàng xóm|út)\b|hàng xóm"
)
# Chỉ dùng khi mô hình đã báo khẩn mà luật dò chữ không rõ nhóm. Chỉ để chọn lời dặn, không để báo khẩn.
NHOM_RONG = [
    ("ran_can", r"\brắn\b"),
    ("nghen", r"(?:kẹt|mắc|hóc).{0,12}(?:họng|cổ).{0,40}(?:tím|xanh|tái|không)"),
    ("bong", r"\bbỏng\b.{0,30}(?:lưng|bụng|ngực|mặt|người)"),
    ("khi_doc", r"khói đám cháy|hít.{0,12}khói|đốt than"),
    ("chay_mau_san", r"(?:mới sinh|vừa sinh|mới đẻ|bầu|mang thai).{0,40}\bmáu\b"),
    ("chay_mau", r"(?:cắt|đứt|đâm|chém|cắn|cứa|vết thương).{0,40}\bmáu\b.{0,15}(?:tuôn|ròng|không|mãi|nhiều|phun)"),
    ("sung_kho_tho", r"ong.{0,12}đốt.{0,40}(?:khó thở|choáng)"),
    ("qua_lieu", r"(?:nhầm|quá|gấp).{0,20}(?:liều|thuốc)|(?:liều|thuốc).{0,20}(?:gấp|quá nhiều)"),
    ("chan_thuong", r"(?:xe|bị).{0,8}(?:đâm|tông)|\b(?:ngã|rơi)\b.{0,50}(?:cổ|lưng|chân|mất cảm giác)"),
    ("bat_tinh", r"đổ gục|gục xuống|không tỉnh"),
    ("lu_lan", r"mê sảng|nói sảng|nói lẫn|lơ mơ"),
    ("dau_nguc", r"(?:tức|đau|nặng).{0,6}ngực|ngực.{0,12}(?:tức|đau|nặng)|tức ở ngực"),
    ("mat_thi_luc", r"mắt.{0,40}(?:không thấy|mờ tịt|tối sầm)"),
    ("kho_tho", r"thở (?:hổn hển|gấp|dốc)|không thở kịp|khó thở"),
]


def la_nguoi_khac(cau):
    # "uống nhầm thuốc của ông nhà": người bệnh vẫn là bác
    chu = re.sub(r"(?:thuốc|viên|vỉ|lọ|chai)(?: \w+){0,5} của (?:" + NGUOI + ")", " ", _chuan(cau))
    if re.search(r"cả bác với|bác với (?:bà|ông) nhà", chu):
        return False
    return bool(re.search(NGUOI, chu))


def nhom_loi_dan(cau, nhom):
    """Chia nhỏ nhóm của luật dò chữ khi lời dặn phải khác nhau."""
    c = _chuan(cau)
    if nhom in ("bat_tinh", "khi_doc", "lu_lan", None) and re.search(KHI_DOC, c):
        if re.search(BAC_NGAT, c) and not la_nguoi_khac(cau):
            return "khi_doc"                   # bác tự kể được thì bác đang tỉnh
        if re.search(KHONG_THO, c):
            return "khi_doc_ngung_tho"
        if re.search(NGAT, c) or (la_nguoi_khac(cau) and re.search(r"lơ mơ|ú ớ|ậm ừ|lả (?:đi|ra)|người lả", c)):
            return "khi_doc_ngat"
    if re.search(KHONG_THO, c) and nhom in ("bat_tinh", "duoi_nuoc", None):
        return "duoi_nuoc_ngung_tho" if re.search(r"đuối|vớt", c) else "ngung_tho"
    if nhom in ("bat_tinh", "lu_lan", None):
        if re.search(r"nắng|trong ô tô|trong xe", c) and re.search(LO_MO + r"|không dậy|ngất", c):
            return "say_nang"
        if re.search(r"tiểu đường", c) and re.search(LO_MO, c):
            return "tieu_duong"
        if nhom and re.search(r"\b(?:rơi|ngã|té)\b", c) and not re.search(r"gục", c):
            return "chan_thuong_dau"
    if nhom == "chay_mau":
        if re.search(r"bầu|mang thai|mới sinh|vừa sinh|mới đẻ", c):
            return "chay_mau_san"
        if re.search(r"(?:nôn|ói|ho|khạc)(?: ra)?(?: \w+){0,3} máu", c):
            return "non_ho_mau"
        if re.search(r"(?:đi ngoài|đại tiện|đi cầu)", c):
            return "ra_mau"
    if nhom is None:
        return next((n for n, mau in NHOM_RONG if re.search(mau, c)), "chung")
    return nhom or "chung"


def loi_dan(cau, nhom):
    ten = nhom_loi_dan(cau, nhom)
    _, bac, khac = LOI_DAN[ten]
    return ten, (khac if la_nguoi_khac(cau) or bac is None else bac)


def tra_loi_khan(cau, kq):
    thay = do_khan(cau)
    if not thay and (not mo_hinh_bao_khan(kq.get("tra_loi")) or chi_noi_gia_dinh(cau, kq.get("tra_loi"))):
        return None
    nhom, ly_do = thay or (None, None)
    ten, dan = loi_dan(cau, nhom)
    if ten.startswith("khi_doc"):              # luật có thể báo "không tỉnh", nhưng gốc là khí độc
        ly_do = "ngạt khói hoặc khí than"
    return cau_dau(ly_do, ten, la_nguoi_khac(cau)) + " " + dan
