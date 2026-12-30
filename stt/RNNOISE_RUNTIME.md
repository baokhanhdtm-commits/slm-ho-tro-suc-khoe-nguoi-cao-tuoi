# RNNoise offline — tích hợp vào STT ngày 17/11/2026

- Backend: RNNoise native, lấy `rnnoise.dll` trong wheel Windows chính thức của PyRNNoise 0.4.5. Bộ trọng số mặc định nằm sẵn trong DLL, được mở bằng `rnnoise_create(NULL)`; khi chạy không tải model hoặc gửi âm thanh ra ngoài.
- Đã đặt runtime riêng trong `D:/graduation_project/.runtime/stt_denoise`; không thay package của Python đang dùng cho Whisper, không nâng/hạ CUDA hoặc driver.
- `stt/denoise.py` gọi trực tiếp C ABI bằng ctypes; không import lớp Python cấp cao của PyRNNoise và không cần cài audiolab/matplotlib cho bước này. Luồng đọc/đổi tần số dùng PyAV đã có.
- Đã tích hợp kỹ thuật và sau đó sinh viên chạy hai nhánh trên bộ chẩn đoán 10 file. Kết quả ngày 17/11 chưa cho thấy cải thiện ổn định: A04 sinh lặp dài hơn, A12 vẫn sinh chữ. Giữ none làm mặc định; chưa có WER chung đã xác minh hoặc kết luận hết sinh lời giả. Chi tiết `outputs/tuan4/stt/SO_SANH_RNNOISE_20261117.md`.

## Cách dùng

Chỉ tạo WAV đã lọc để nghe thử, chưa gọi STT:

```powershell
Set-Location D:\graduation_project
python stt\voice_to_text.py denoise --audio D:\graduation_project\am_thanh_dau_vao\voice1.wav
```

Chạy small với RNNoise cho một file:

```powershell
python stt\voice_to_text.py transcribe --audio D:\graduation_project\am_thanh_dau_vao\voice1.wav --model small --denoise rnnoise
```

Chạy cho cả thư mục:

```powershell
python stt\voice_to_text.py batch --folder D:\graduation_project\am_thanh_dau_vao --model small --denoise rnnoise
```

- `--denoise none` hoặc không truyền tùy chọn: luồng không khử nhiễu, dùng để giữ mốc đối chiếu. Không âm thầm đổi baseline đã chạy trước đó.
- `--denoise rnnoise`: giải mã nguồn thành mono 48 kHz -> RNNoise -> lưu WAV PCM16 48 kHz -> giải mã bản đã lọc thành mono 16 kHz -> VAD -> Whisper cùng tham số cũ.
- Mỗi lần chạy tạo thư mục mới tại `outputs/tuan4/stt/runs`. Bản đã lọc nằm trong `denoised`, tên giữ cả phần mở rộng nguồn để phân biệt file cùng tên khác định dạng. JSON lưu đường dẫn/hash nguồn và bản lọc, cấu hình backend, thời gian khử nhiễu và thời gian STT.
- Tệp nguồn được giữ nguyên. Không tự xóa câu nhận sai, sửa số/phủ định hoặc gửi text vào Qwen. Nếu thiếu/sai DLL thì báo lỗi; không tự tải thư viện hoặc tự chuyển về không lọc rồi báo đã khử nhiễu.
- Giới hạn pilot vẫn là 0,25–120 giây/file. Đầu ra giữ số mẫu/độ dài ở 48 kHz sau khi bù trễ và xả phần cuối; không cắt đoạn yên lặng bằng ngưỡng âm lượng. VAD chỉ chạy sau bước này.

## Phiên bản và thiết lập cố định

| Thành phần | Giá trị |
|---|---|
| Wheel | pyrnnoise-0.4.5-py3-none-win_amd64.whl |
| SHA-256 wheel | f46015e5a58212d2883bf8e5a2cafb3c6b115176d8039f8340132cb24866b7da |
| SHA-256 DLL | 06770aeb8855ef942b5dcdb436f84dfdd5867b716ba4b4c8a2c66ade03197f31 |
| Mẫu/khung | 480 mẫu, 48 kHz, mono |
| Bù trễ build đã ghim | 960 mẫu / 20 ms; xả đệm cuối và giữ đúng độ dài |
| Trạng thái RNNoise | Tạo mới/hủy riêng cho mỗi file, không truyền trạng thái từ file trước |
| Gain | Không tự khuếch đại/chuẩn hóa độ lớn; chỉ giới hạn khi mã hóa PCM16 |
| Model STT/beam/VAD | Giữ cấu hình hiện tại, không đổi cùng lúc với khử nhiễu |

- Manifest ở `stt/rnnoise_runtime.json`, chứa hash và nguồn runtime. DLL được kiểm tra hash trước khi nạp.
- Kiểm tra delay qua tương quan tín hiệu cho đỉnh xấp xỉ 960 mẫu; bộ lọc pha có thể lệch đỉnh vài mẫu. Đây là kiểm tra căn chỉnh kỹ thuật, không phải đánh giá lời nói.
- Speech probability do RNNoise trả về chỉ được ghi làm chẩn đoán; không dùng làm ngưỡng tự động chấp nhận bản chép, xóa lời nói hoặc khẳng định âm thanh đúng.
- `file_processing_seconds` cộng các phần khử nhiễu/đọc file/VAD/sinh các đoạn STT. Thời gian nạp DLL và model ghi riêng; chưa gồm thu âm, truyền file, Qwen hoặc SQLite.

## Chuẩn bị runtime trên máy khác

- Máy hiện tại đã có wheel và runtime. Nếu sao chép nguyên dự án cùng `.runtime/stt_denoise`, không cần tải lại.
- Khi cần chuẩn bị từ đầu trên Windows 64-bit, tải wheel từ PyPI trong bước cài đặt, đối chiếu hash với manifest, rồi cài vào thư mục riêng. Đây là bước chuẩn bị thư viện, không phải kết nối mạng trong luồng xử lý âm thanh.

```powershell
python -m pip download pyrnnoise==0.4.5 --index-url https://pypi.org/simple --only-binary=:all: --no-deps --dest D:\graduation_project\.runtime\stt_denoise\wheels
Get-FileHash D:\graduation_project\.runtime\stt_denoise\wheels\pyrnnoise-0.4.5-py3-none-win_amd64.whl -Algorithm SHA256
python -m pip install --no-index --no-deps --no-compile --target D:\graduation_project\.runtime\stt_denoise\site-packages D:\graduation_project\.runtime\stt_denoise\wheels\pyrnnoise-0.4.5-py3-none-win_amd64.whl
python stt\voice_to_text.py check
```

## Kiểm tra và phần so sánh để sau

- Đã qua 28 kiểm thử STT/khử nhiễu, gồm gọi DLL thật, tín hiệu hữu hạn, độ dài/đuôi file, cách ly trạng thái, giữ hash nguồn, chặn ghi đè, chặn DLL khác bản ghim, truyền đúng bản lọc sang STT và giữ thời gian tiền xử lý. Đã sửa thêm việc in bản chép tiếng Việt khi terminal Windows mặc định cp1252. Phép chạy thật một file qua RNNoise -> VAD -> small với kết nối Python socket bị chặn là smoke test kỹ thuật, không phải phép đo chất lượng.
- Sau bước tích hợp, sinh viên đã chạy hai nhánh none/rnnoise trên cùng 10 WAV bằng batch. Đã đối chiếu hash và cùng tham số model; so sánh theo text/điều kiện pilot, chưa chấm WER chung. Khi đo định lượng tiếp cần bản chép đã nghe xác minh. Có thể dùng `evaluate --models small --denoise none` và `evaluate --models small --denoise rnnoise` cho bộ pilot hiện có sau khi rà tham chiếu.
- Khi đo cần ghi lỗi từ quan trọng, ca chỉ tiếng nền sinh chữ, ca có lời bị mất, WER theo quy tắc đã chốt và tổng thời gian gồm khử nhiễu. Thử cả tiếng nền thật và giọng nhỏ; phần âm thanh đã dùng chỉnh cấu hình không được gọi là đánh giá độc lập mới.
- RNNoise không bảo đảm loại hết tiếng ti vi/người khác nói, hallucination hoặc mọi loại nhiễu. Giữ bước nghe/xác nhận và yêu cầu thu lại khi cần.

Nguồn: [PyRNNoise 0.4.5 trên PyPI](https://pypi.org/project/pyrnnoise/0.4.5/), [PyRNNoise](https://github.com/pengzhendong/pyrnnoise), [RNNoise](https://github.com/xiph/rnnoise). Giấy phép RNNoise ở `stt/RNNOISE_COPYING.txt`; giấy phép PyRNNoise đi kèm runtime tại `.runtime/stt_denoise/site-packages/pyrnnoise-0.4.5.dist-info/licenses/LICENSE`.
