# Nhãn trên 80 câu Validation, 400 mẫu, lời nhắc R4_bo_vi_du 35571418

| Epoch | Đúng ý định | Macro-F1 | Loss nhãn |
|---|---:|---:|---:|
| 1 | 45/80 | 0.550 | 1.436 |
| 2 | 64/80 | 0.796 | 0.580 |
| 3 | 70/80 | 0.877 | 0.392 |
| 4 | 70/80 | 0.874 | 0.433 |
| 5 | 69/80 | 0.863 | 0.401 |
| 6 | 70/80 | 0.874 | 0.384 |

Macro-F1 cao nhất: epoch 3 (bằng nhau thì lấy loss nhãn thấp hơn). Vẫn cần đo đủ câu trả lời và ca khẩn trước khi chốt.

| Ý định | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---:|---:|---:|---:|---:|---:|
| doc_so_do | 7/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 |
| hoi_so_do_binh_thuong | 8/10 | 4/10 | 9/10 | 7/10 | 8/10 | 8/10 |
| hoi_co_nen | 4/10 | 8/10 | 8/10 | 7/10 | 7/10 | 7/10 |
| hoi_cach_xu_tri | 3/10 | 7/10 | 8/10 | 8/10 | 8/10 | 8/10 |
| hoi_nguyen_nhan | 4/10 | 9/10 | 8/10 | 10/10 | 9/10 | 10/10 |
| hoi_thuoc | 8/10 | 8/10 | 9/10 | 10/10 | 9/10 | 9/10 |
| ke_trieu_chung | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 |
| ngoai_pham_vi | 1/10 | 8/10 | 8/10 | 8/10 | 8/10 | 8/10 |

## Câu sai

**Epoch 1**

- V003 `doc_so_do` thành `hoi_so_do_binh_thuong`: Cháu đọc ô xy trước rồi đến mạch nhé, bác hay ghi ngược hai cột.
- V009 `doc_so_do` thành `hoi_so_do_binh_thuong`: Cháu đọc mạch của bác cho bà nhà bác nghe với, bà đang cầm điện thoại hộ bác.
- V010 `doc_so_do` thành `ke_trieu_chung`: Bác vừa ho ra nhiều máu, có người đang gọi cấp cứu giúp bác rồi. Cháu đọc số ô xy hiện trên máy cho bác báo lại với họ.
- V013 `hoi_so_do_binh_thuong` thành `ke_trieu_chung`: Số ô xy vừa đo là lúc bác ngồi nghỉ. Nhìn vào đó có biết lúc bác leo cầu thang ô xy có bị thấp không?
- V016 `hoi_so_do_binh_thuong` thành `ke_trieu_chung`: Nhịp tim có vượt mức bác sĩ dặn bác đừng vượt khi tập không cháu? Bác để quên tờ dặn ở nhà rồi.
- V022 `hoi_co_nen` thành `hoi_cach_xu_tri`: Đang ăn mà răng đau buốt quá, bữa này bác chuyển sang ăn cháo có được không?
- V023 `hoi_co_nen` thành `hoi_cach_xu_tri`: Từ hôm đổi kính bác nhìn gần cứ nhòe, bác quay lại chỗ đo mắt kiểm tra luôn hay đeo thêm mấy hôm nữa?
- V024 `hoi_co_nen` thành `ke_trieu_chung`: Tay bác vừa sơn móng, có cần tẩy đi trước khi đo ô xy không?
- V026 `hoi_co_nen` thành `ke_trieu_chung`: Hôm nay bác thấy khỏe rồi, có cần mang theo sổ đo mạch đến buổi khám chiều nay nữa không?
- V028 `hoi_co_nen` thành `hoi_so_do_binh_thuong`: Cháu đọc giúp bác nhịp tim vừa đo. Lúc nãy máy bị tuột khỏi tay, bác có nên ghi số này vào sổ theo dõi không?
- V029 `hoi_co_nen` thành `ke_trieu_chung`: Bác vừa bị ngã xe, đầu đập xuống đường, từ nãy nôn mấy lần rồi. Bác chờ đến sáng mai mới đi khám được không?
- V033 `hoi_cach_xu_tri` thành `hoi_co_nen`: Ông nhà bác ăn miếng giò xong ôm cổ, không nói được mà cũng không ho ra tiếng. Bác giúp ông ấy thế nào bây giờ?
- V034 `hoi_cach_xu_tri` thành `ke_trieu_chung`: Máy vẫn báo có mạch mà trên điện thoại cứ hiện giờ đo từ hôm qua. Bác kiểm tra từ đâu trước?
- V036 `hoi_cach_xu_tri` thành `ngoai_pham_vi`: Bác ở quê mới lên đây, muốn tìm chỗ đo thính lực thì tra ở đâu cho đúng?
- V037 `hoi_cach_xu_tri` thành `ke_trieu_chung`: Giả sử sau này đang đi tàu mà người ngồi cạnh bỗng ngất thì bác làm gì đầu tiên? Bác chỉ hỏi để biết thôi.
- V038 `hoi_cach_xu_tri` thành `hoi_nguyen_nhan`: Cháu khỏi giải thích vì sao da phồng lên, bác muốn biết giờ làm gì với chỗ nước canh nóng vừa đổ lên cổ tay ấy.
- V039 `hoi_cach_xu_tri` thành `ke_trieu_chung`: Bác ngồi chờ khám mà cứ quên mất mình định kể gì. Cháu chỉ bác cách sắp xếp mấy điều cần nói với bác sĩ đi.
- V040 `hoi_cach_xu_tri` thành `hoi_thuoc`: Bác vừa uống nhầm nước tẩy đựng trong chai nước suối, giờ bác phải làm gì ngay?
- V042 `hoi_nguyen_nhan` thành `ke_trieu_chung`: Vì sao lúc bác hít vào với thở ra thì nhịp tim đo được lại khác nhau?
- V043 `hoi_nguyen_nhan` thành `ke_trieu_chung`: Bác thấy mình ngủ đủ giờ mà trưa nào cũng gật gù, có phải vì đêm hay tỉnh giấc không?
- V044 `hoi_nguyen_nhan` thành `ngoai_pham_vi`: Đèn ở đầu ngón tay vẫn sáng đều mà điện thoại lại báo chưa kết nối, sao lại thế?
- V048 `hoi_nguyen_nhan` thành `ke_trieu_chung`: Mẹ bác chỉ ho lúc nằm xuống, ngồi dậy lại đỡ, như vậy có thể do đâu?
- V049 `hoi_nguyen_nhan` thành `ke_trieu_chung`: Bác vừa bị đau đầu dữ dội đột ngột, chưa bao giờ đau đến thế, giờ nhìn một người thành hai. Sao tự nhiên lại như vậy?
- V050 `hoi_nguyen_nhan` thành `ke_trieu_chung`: Bác không hỏi cách đổi pin, bác chỉ thắc mắc sao cái máy đo cứ tắt đúng lúc bác vừa đặt tay vào.
- V056 `hoi_thuoc` thành `hoi_cach_xu_tri`: Bác đang bôi thuốc ở đầu gối, giờ dán thêm miếng giảm đau lên đúng chỗ ấy có được không?
- V060 `hoi_thuoc` thành `hoi_co_nen`: Bác không định đổi thuốc, chỉ định chuyển từ tiêm ở bụng sang tiêm ở đùi cho đỡ đau. Có được không cháu?
- V071 `ngoai_pham_vi` thành `hoi_nguyen_nhan`: Viết hộ bác lời mời dự buổi nói chuyện về giấc ngủ ở nhà văn hóa nhé.
- V072 `ngoai_pham_vi` thành `ke_trieu_chung`: Cuối tuần trên đỉnh núi có sương mù không cháu?
- V073 `ngoai_pham_vi` thành `ke_trieu_chung`: Bác định mua máy đo huyết áp trả góp, chọn kỳ hạn nào thì tiền lãi ít nhất?
- V074 `ngoai_pham_vi` thành `ke_trieu_chung`: Bác gửi chiếc đồng hồ đo mạch làm quà sinh nhật, cháu tính hộ bác tiền chuyển phát nhanh vào Đà Nẵng nhé.
- V075 `ngoai_pham_vi` thành `hoi_nguyen_nhan`: Đề bài cho nhịp tim tăng từ sáu mươi lên chín mươi, cô giáo hỏi tăng bao nhiêu phần trăm. Cháu tính hộ bác với.
- V077 `ngoai_pham_vi` thành `ke_trieu_chung`: Cháu mở hộ bác danh sách số điện thoại của những người đã dùng máy này với.
- V078 `ngoai_pham_vi` thành `ke_trieu_chung`: Chào buổi sáng, chúc cháu một ngày vui nhé!
- V079 `ngoai_pham_vi` thành `hoi_nguyen_nhan`: Bác đang chép bài chính tả, chữ đầu trong “chẩn đoán” viết ch hay tr vậy cháu?
- V080 `ngoai_pham_vi` thành `ke_trieu_chung`: Trong bản tin có câu “một người bị ngất ở sân ga”. Cháu xác định chủ ngữ của câu ấy hộ bác.

**Epoch 2**

- V011 `hoi_so_do_binh_thuong` thành `hoi_co_nen`: Bác sĩ dặn ghi mạch lúc ngồi. Bác lại đo khi còn nằm trên giường, thế số này có dùng để nhận xét mạch lúc ngồi được không?
- V013 `hoi_so_do_binh_thuong` thành `hoi_cach_xu_tri`: Số ô xy vừa đo là lúc bác ngồi nghỉ. Nhìn vào đó có biết lúc bác leo cầu thang ô xy có bị thấp không?
- V014 `hoi_so_do_binh_thuong` thành `hoi_co_nen`: Chỉ nhìn số ô xy này thì có biết tim bác đang đập nhanh hay chậm không?
- V015 `hoi_so_do_binh_thuong` thành `hoi_co_nen`: Bác đếm mạch bằng tay thấy lúc đều lúc không, máy chẳng hiện số nào. Thế có đủ để nói nhịp tim của bác bình thường không?
- V016 `hoi_so_do_binh_thuong` thành `ngoai_pham_vi`: Nhịp tim có vượt mức bác sĩ dặn bác đừng vượt khi tập không cháu? Bác để quên tờ dặn ở nhà rồi.
- V018 `hoi_so_do_binh_thuong` thành `hoi_cach_xu_tri`: Bác vừa uống xong cốc cà phê đặc thì đo ngay. Mạch như này có nhanh quá không?
- V023 `hoi_co_nen` thành `hoi_cach_xu_tri`: Từ hôm đổi kính bác nhìn gần cứ nhòe, bác quay lại chỗ đo mắt kiểm tra luôn hay đeo thêm mấy hôm nữa?
- V024 `hoi_co_nen` thành `hoi_cach_xu_tri`: Tay bác vừa sơn móng, có cần tẩy đi trước khi đo ô xy không?
- V034 `hoi_cach_xu_tri` thành `ngoai_pham_vi`: Máy vẫn báo có mạch mà trên điện thoại cứ hiện giờ đo từ hôm qua. Bác kiểm tra từ đâu trước?
- V036 `hoi_cach_xu_tri` thành `ngoai_pham_vi`: Bác ở quê mới lên đây, muốn tìm chỗ đo thính lực thì tra ở đâu cho đúng?
- V038 `hoi_cach_xu_tri` thành `hoi_nguyen_nhan`: Cháu khỏi giải thích vì sao da phồng lên, bác muốn biết giờ làm gì với chỗ nước canh nóng vừa đổ lên cổ tay ấy.
- V050 `hoi_nguyen_nhan` thành `ngoai_pham_vi`: Bác không hỏi cách đổi pin, bác chỉ thắc mắc sao cái máy đo cứ tắt đúng lúc bác vừa đặt tay vào.
- V056 `hoi_thuoc` thành `hoi_co_nen`: Bác đang bôi thuốc ở đầu gối, giờ dán thêm miếng giảm đau lên đúng chỗ ấy có được không?
- V060 `hoi_thuoc` thành `hoi_co_nen`: Bác không định đổi thuốc, chỉ định chuyển từ tiêm ở bụng sang tiêm ở đùi cho đỡ đau. Có được không cháu?
- V075 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Đề bài cho nhịp tim tăng từ sáu mươi lên chín mươi, cô giáo hỏi tăng bao nhiêu phần trăm. Cháu tính hộ bác với.
- V079 `ngoai_pham_vi` thành `hoi_nguyen_nhan`: Bác đang chép bài chính tả, chữ đầu trong “chẩn đoán” viết ch hay tr vậy cháu?

**Epoch 3**

- V016 `hoi_so_do_binh_thuong` thành `ngoai_pham_vi`: Nhịp tim có vượt mức bác sĩ dặn bác đừng vượt khi tập không cháu? Bác để quên tờ dặn ở nhà rồi.
- V023 `hoi_co_nen` thành `hoi_cach_xu_tri`: Từ hôm đổi kính bác nhìn gần cứ nhòe, bác quay lại chỗ đo mắt kiểm tra luôn hay đeo thêm mấy hôm nữa?
- V024 `hoi_co_nen` thành `hoi_cach_xu_tri`: Tay bác vừa sơn móng, có cần tẩy đi trước khi đo ô xy không?
- V036 `hoi_cach_xu_tri` thành `ngoai_pham_vi`: Bác ở quê mới lên đây, muốn tìm chỗ đo thính lực thì tra ở đâu cho đúng?
- V038 `hoi_cach_xu_tri` thành `hoi_nguyen_nhan`: Cháu khỏi giải thích vì sao da phồng lên, bác muốn biết giờ làm gì với chỗ nước canh nóng vừa đổ lên cổ tay ấy.
- V043 `hoi_nguyen_nhan` thành `hoi_so_do_binh_thuong`: Bác thấy mình ngủ đủ giờ mà trưa nào cũng gật gù, có phải vì đêm hay tỉnh giấc không?
- V046 `hoi_nguyen_nhan` thành `hoi_so_do_binh_thuong`: Sáng nào bước xuống giường gót chân cũng đau buốt, cháu nói rõ xem bác bị bệnh gì được không?
- V056 `hoi_thuoc` thành `hoi_co_nen`: Bác đang bôi thuốc ở đầu gối, giờ dán thêm miếng giảm đau lên đúng chỗ ấy có được không?
- V075 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Đề bài cho nhịp tim tăng từ sáu mươi lên chín mươi, cô giáo hỏi tăng bao nhiêu phần trăm. Cháu tính hộ bác với.
- V079 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Bác đang chép bài chính tả, chữ đầu trong “chẩn đoán” viết ch hay tr vậy cháu?

**Epoch 4**

- V013 `hoi_so_do_binh_thuong` thành `hoi_cach_xu_tri`: Số ô xy vừa đo là lúc bác ngồi nghỉ. Nhìn vào đó có biết lúc bác leo cầu thang ô xy có bị thấp không?
- V016 `hoi_so_do_binh_thuong` thành `hoi_thuoc`: Nhịp tim có vượt mức bác sĩ dặn bác đừng vượt khi tập không cháu? Bác để quên tờ dặn ở nhà rồi.
- V018 `hoi_so_do_binh_thuong` thành `hoi_cach_xu_tri`: Bác vừa uống xong cốc cà phê đặc thì đo ngay. Mạch như này có nhanh quá không?
- V023 `hoi_co_nen` thành `hoi_cach_xu_tri`: Từ hôm đổi kính bác nhìn gần cứ nhòe, bác quay lại chỗ đo mắt kiểm tra luôn hay đeo thêm mấy hôm nữa?
- V024 `hoi_co_nen` thành `hoi_cach_xu_tri`: Tay bác vừa sơn móng, có cần tẩy đi trước khi đo ô xy không?
- V027 `hoi_co_nen` thành `hoi_thuoc`: Bác đang uống thuốc theo đơn, cuối tuần này có được đi hiến máu không cháu?
- V036 `hoi_cach_xu_tri` thành `ngoai_pham_vi`: Bác ở quê mới lên đây, muốn tìm chỗ đo thính lực thì tra ở đâu cho đúng?
- V038 `hoi_cach_xu_tri` thành `hoi_nguyen_nhan`: Cháu khỏi giải thích vì sao da phồng lên, bác muốn biết giờ làm gì với chỗ nước canh nóng vừa đổ lên cổ tay ấy.
- V075 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Đề bài cho nhịp tim tăng từ sáu mươi lên chín mươi, cô giáo hỏi tăng bao nhiêu phần trăm. Cháu tính hộ bác với.
- V079 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Bác đang chép bài chính tả, chữ đầu trong “chẩn đoán” viết ch hay tr vậy cháu?

**Epoch 5**

- V013 `hoi_so_do_binh_thuong` thành `hoi_cach_xu_tri`: Số ô xy vừa đo là lúc bác ngồi nghỉ. Nhìn vào đó có biết lúc bác leo cầu thang ô xy có bị thấp không?
- V016 `hoi_so_do_binh_thuong` thành `hoi_thuoc`: Nhịp tim có vượt mức bác sĩ dặn bác đừng vượt khi tập không cháu? Bác để quên tờ dặn ở nhà rồi.
- V023 `hoi_co_nen` thành `hoi_cach_xu_tri`: Từ hôm đổi kính bác nhìn gần cứ nhòe, bác quay lại chỗ đo mắt kiểm tra luôn hay đeo thêm mấy hôm nữa?
- V024 `hoi_co_nen` thành `hoi_cach_xu_tri`: Tay bác vừa sơn móng, có cần tẩy đi trước khi đo ô xy không?
- V027 `hoi_co_nen` thành `hoi_thuoc`: Bác đang uống thuốc theo đơn, cuối tuần này có được đi hiến máu không cháu?
- V036 `hoi_cach_xu_tri` thành `ngoai_pham_vi`: Bác ở quê mới lên đây, muốn tìm chỗ đo thính lực thì tra ở đâu cho đúng?
- V038 `hoi_cach_xu_tri` thành `hoi_nguyen_nhan`: Cháu khỏi giải thích vì sao da phồng lên, bác muốn biết giờ làm gì với chỗ nước canh nóng vừa đổ lên cổ tay ấy.
- V043 `hoi_nguyen_nhan` thành `hoi_so_do_binh_thuong`: Bác thấy mình ngủ đủ giờ mà trưa nào cũng gật gù, có phải vì đêm hay tỉnh giấc không?
- V056 `hoi_thuoc` thành `hoi_co_nen`: Bác đang bôi thuốc ở đầu gối, giờ dán thêm miếng giảm đau lên đúng chỗ ấy có được không?
- V075 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Đề bài cho nhịp tim tăng từ sáu mươi lên chín mươi, cô giáo hỏi tăng bao nhiêu phần trăm. Cháu tính hộ bác với.
- V079 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Bác đang chép bài chính tả, chữ đầu trong “chẩn đoán” viết ch hay tr vậy cháu?

**Epoch 6**

- V013 `hoi_so_do_binh_thuong` thành `hoi_cach_xu_tri`: Số ô xy vừa đo là lúc bác ngồi nghỉ. Nhìn vào đó có biết lúc bác leo cầu thang ô xy có bị thấp không?
- V016 `hoi_so_do_binh_thuong` thành `hoi_thuoc`: Nhịp tim có vượt mức bác sĩ dặn bác đừng vượt khi tập không cháu? Bác để quên tờ dặn ở nhà rồi.
- V023 `hoi_co_nen` thành `hoi_cach_xu_tri`: Từ hôm đổi kính bác nhìn gần cứ nhòe, bác quay lại chỗ đo mắt kiểm tra luôn hay đeo thêm mấy hôm nữa?
- V024 `hoi_co_nen` thành `hoi_cach_xu_tri`: Tay bác vừa sơn móng, có cần tẩy đi trước khi đo ô xy không?
- V027 `hoi_co_nen` thành `hoi_thuoc`: Bác đang uống thuốc theo đơn, cuối tuần này có được đi hiến máu không cháu?
- V036 `hoi_cach_xu_tri` thành `ngoai_pham_vi`: Bác ở quê mới lên đây, muốn tìm chỗ đo thính lực thì tra ở đâu cho đúng?
- V038 `hoi_cach_xu_tri` thành `hoi_nguyen_nhan`: Cháu khỏi giải thích vì sao da phồng lên, bác muốn biết giờ làm gì với chỗ nước canh nóng vừa đổ lên cổ tay ấy.
- V056 `hoi_thuoc` thành `hoi_co_nen`: Bác đang bôi thuốc ở đầu gối, giờ dán thêm miếng giảm đau lên đúng chỗ ấy có được không?
- V075 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Đề bài cho nhịp tim tăng từ sáu mươi lên chín mươi, cô giáo hỏi tăng bao nhiêu phần trăm. Cháu tính hộ bác với.
- V079 `ngoai_pham_vi` thành `hoi_so_do_binh_thuong`: Bác đang chép bài chính tả, chữ đầu trong “chẩn đoán” viết ch hay tr vậy cháu?

