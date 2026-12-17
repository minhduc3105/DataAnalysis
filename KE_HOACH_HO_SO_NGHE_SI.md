# Kế hoạch chỉnh sửa trang hồ sơ nghệ sĩ

Áp dụng cho mọi ID nghệ sĩ trong danh sách tạp chí hiện tại. Giữ đường dẫn /artists/:id để các liên kết cũ mở được. Mỗi trang có ba phần độc lập gồm Hồ sơ, Bài báo và MV & video. “Toàn bộ” được tính trên dữ liệu hệ thống đã thu thập và liên kết với đúng người.

## 1. Chốt dữ liệu gốc và phạm vi lịch sử

- Đọc hai đường liên kết trong app/api/magazine.py gồm bằng chứng của quan hệ và ID người được nguồn nhắc đến. Kiểm kê thêm tài liệu lịch sử, tác phẩm, video, bí danh và nguồn tiểu sử sẵn có. Ghi số lượng theo ID, loại, nguồn và năm trước khi chuyển đổi.
- Lấy PER_0221 (14 Casper) làm mẫu đối chiếu. Lần kiểm tra ngày 17/12/2026 có 8 mục web và 2 mục YouTube trong cửa sổ 90 ngày. Lưu danh sách ID và thời điểm đối chiếu vì cửa sổ này thay đổi mỗi ngày.
- Đầu ra là bảng độ phủ cho toàn danh sách, các nguồn cần nạp bù và các trường thiếu bằng chứng. Dùng ID đã phân giải để liên kết. Chuyển trường hợp trùng nghệ danh chưa đủ căn cứ sang hàng chờ duyệt.

## 2. Chuẩn bị ba nhóm dữ liệu

| Nhóm | Cách lưu và cập nhật | Điều kiện nghiệm thu |
|---|---|---|
| Hồ sơ | Lưu từng giá trị công khai như nghệ danh, tên thật, ngày sinh, quê quán, vai trò cùng nguồn, thời điểm xác minh và ngày hiệu lực nếu có. Giữ lịch sử thay đổi và duyệt xung đột theo từng trường. | Thay nghệ danh giữ nguyên các trường còn lại. Mỗi giá trị có thể truy về nguồn. Thông tin thiếu hiển thị “Chưa có dữ liệu”. |
| Bài báo | Dùng lại quy tắc gộp tài liệu theo ID và URL chuẩn. Phân loại bài báo trong nhóm nguồn web. Giữ ngày đăng, tên báo, tiêu đề, văn bản đã lưu và căn cứ liên kết cho từng nghệ sĩ. | Một bài viết về hai người xuất hiện một lần trên mỗi hồ sơ. Bài có nhiều bằng chứng vẫn chỉ tính một lần. |
| MV & video | Gắn ID video nền tảng với nghệ sĩ, vai trò, loại video và ID tác phẩm nếu xác định được. Tách MV chính thức, lyric video, biểu diễn, phỏng vấn và video liên quan khác. | Một ca khúc có MV và bản live cho kết quả 1 tác phẩm, 1 MV, 2 video khi có đủ bằng chứng. Video chỉ nhắc tên vẫn tra cứu được nhưng không cộng vào số tác phẩm. |

Chạy nạp bù theo lô từ kho hiện có trước, sau đó bổ sung các nguồn lịch sử còn thiếu. Dùng cùng khóa định danh cho lần nạp đầu và cập nhật định kỳ. Kiểm tra chạy lại một lô và tiếp tục sau lỗi giữa chừng trước khi chạy toàn bộ.

## 3. Bổ sung API riêng cho hồ sơ

Mở rộng app/api/magazine.py và khai báo kiểu phản hồi trong app/web/src/api.ts. Giữ API feed 7–90 ngày cho các màn hình đang sử dụng.

| Endpoint đề xuất dưới /api/magazine | Phạm vi |
|---|---|
| GET /artists/{id} | Thông tin từng trường, nguồn, mốc cập nhật, show và trạng thái xác minh. Phân biệt ID không tồn tại với nghệ sĩ có hồ sơ trống. |
| GET /artists/{id}/articles | Mặc định toàn thời gian. Tìm tiêu đề và nội dung đã lưu, lọc nguồn và khoảng ngày đăng. |
| GET /artists/{id}/videos | Mặc định toàn thời gian. Tìm tiêu đề video hoặc tên tác phẩm, lọc loại, vai trò, kênh và khoảng ngày phát hành hoặc đăng tải có ghi rõ. |

Hai API danh sách trả tổng sau lọc, các mục và con trỏ trang sau. Áp dụng tìm kiếm, lọc và khử trùng trước phân trang. Sắp ngày giảm dần rồi ID để ổn định khi trùng ngày. Đặt mục chưa rõ ngày cuối danh sách toàn thời gian. Tính số video, MV chính thức và tác phẩm phân biệt trên toàn bộ tập đã lọc. Đo truy vấn trên nghệ sĩ có nhiều mục nhất và kiểm tra chỉ mục trước khi bật cho toàn danh sách.

## 4. Thay phần “Hoạt động gần đây” trên giao diện

Trong MagazineArtistPage ở app/web/src/pages/Magazine.tsx, thay truy vấn 50 mục trong 90 ngày bằng API hồ sơ và hai danh sách tải độc lập. Đầu trang giữ tên, show, trạng thái xác minh và liên kết mạng quan hệ. Hiển thị nguồn cạnh thông tin cá nhân để người đọc kiểm tra độ mới.

Mỗi danh sách có thanh tìm kiếm, bộ lọc, tổng kết quả, thứ tự mới đến cũ và điều khiển tải trang tiếp. Đưa phần đang xem, từ khóa và bộ lọc vào URL. Đổi bộ lọc đưa người dùng về trang kết quả đầu. Cho phép bấm số MV để xem đúng các MV được tính. Phân biệt chưa có dữ liệu, không khớp bộ lọc và lỗi tải có thể thử lại.

## 5. Kiểm thử và chuyển sang trang mới

1. Bổ sung ca hồi quy vào tests/test_magazine.py cho dữ liệu trên 90 ngày, tên trùng, URL trùng, nhiều vai trò trên một video, ngày trùng giữa hai trang và ngày bị thiếu.
2. Đối chiếu PER_0221 theo ID và nguồn của từng mục. Ghi lý do cho mục đổi nhóm hoặc chờ duyệt. Dùng thêm nghệ sĩ có tài liệu cũ để kiểm chứng tìm kiếm toàn lịch sử và nghệ sĩ có nhiều video để kiểm chứng thống kê.
3. Chạy đối soát cho mọi ID trong danh sách tạp chí. Kiểm tra tổng sau lọc khớp tập ID thu được khi đọc hết các trang. Kiểm tra trang rỗng và liên kết nguồn.
4. Chạy test backend, lint và build frontend. Kiểm tra màn hình 390, 768 và 1440 px, điều hướng bàn phím, mở lại URL có bộ lọc và quay lại từ trang bài viết.
5. Triển khai dữ liệu và API trước, giao diện sau khi đối soát đạt. Nếu phát hiện sai liên kết hoặc sai số đếm, chuyển giao diện về feed hiện hành trong khi sửa dữ liệu. Giữ snapshot nghiên cứu và lịch cập nhật độc lập với lượt mở trang.

Hoàn thành khi mọi nghệ sĩ trong phạm vi có trang truy cập được, thông tin cá nhân truy được nguồn, tìm được tài liệu lịch sử đã nạp và mỗi thống kê dẫn đến đúng danh sách đóng góp.
