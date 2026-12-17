# Hồ sơ nghệ sĩ

[Kiểm kê CSV ngày 17/12/2026](artist_archive_inventory_2026-12-17.json) bao phủ 225 ID từ danh sách show đã đối chiếu. Có 2.918 bài báo phù hợp để nạp từ kho cục bộ. Báo cáo ghi số lượng theo ID, nền tảng, nguồn và năm, các trường tiểu sử còn thiếu nguồn và các ứng viên trùng danh tính đang cần duyệt. Số ứng viên tác phẩm trong đồ thị cục bộ bao gồm quan hệ chờ kiểm tra.

Kho CSV khôi phục được 4 bài báo của 14 Casper trong cửa sổ 19/09–17/12/2026. Hai ID VTV có cùng URL và đã được gộp. Một bài VietNamNet nằm trong tệp loại bỏ vì ngoài luồng tin mới. Chênh lệch so với 8 bài báo và 2 video trong kế hoạch cần đối chiếu lại với Neo4j và kho thu thập YouTube trước khi đưa giao diện lên môi trường đang phục vụ người dùng.

## Nạp và đối soát

Từ thư mục repo, chạy kiểm kê trước. Tùy chọn `--write` ghi từng lô có giao dịch riêng vào Neo4j được cấu hình trong `.env`. Lệnh có thể chạy lại sau khi một lô lỗi. Tùy chọn `--verify` đọc toàn bộ trang theo từng ID, kiểm tra tổng và danh sách MV, đo thời gian đọc và lưu trạng thái chỉ mục. Nên đối soát tại khoảng thời gian dữ liệu tạm ổn định để các lần đọc cùng một tập tài liệu.

```bash
.venv/bin/python -m scripts.backfill_artist_archive --as-of 2026-12-17 --report /tmp/artist-archive-before.json
.venv/bin/python -m scripts.backfill_artist_archive --as-of 2026-12-17 --report /tmp/artist-archive-after.json --write --verify
```

Có thể truyền `--claims path.csv` để nạp hồ sơ đã đối chiếu theo các cột `artist_id,field,value,source_url,status,verified_at,valid_from,valid_to`. Ngày dùng ISO `YYYY-MM-DD`. Các trạng thái là `pending`, `verified`, `rejected` và `superseded`. Mỗi giá trị được lưu riêng. Khi đổi nghệ danh, có thể kết thúc hiệu lực của giá trị cũ bằng `valid_to` và thêm bản ghi mới. Hai giá trị hiện hành trái nhau đưa trường vào trạng thái chờ đối chiếu. Nghệ danh công bố trong danh sách show là nguồn mặc định khi chưa có giá trị hiện hành được duyệt riêng.

Truyền `--videos path.csv` để cập nhật các video đã có trong đồ thị theo `video_id,kind,release_date,source_url`. Các loại được hỗ trợ là `official_mv`, `lyric`, `performance`, `interview` và `other`. Các vai trò và tác phẩm chỉ được tính khi có bằng chứng video cùng ID tác phẩm đã xác minh. Phần dữ liệu cần nạp thêm gồm hồ sơ công khai có nguồn, video từ kênh chính thức và tài liệu từ những năm hoặc nguồn còn thiếu trong báo cáo. Duyệt các ID trùng tên trước khi nạp từ nguồn mới.

Phát hành API và hoàn tất đối soát trước khi cập nhật frontend. Cấu hình `VITE_ARTIST_ARCHIVE=false` khi build để trả trang nghệ sĩ về feed 90 ngày. Bộ lập lịch hiện hành tiếp tục nạp bài mới và lưu nội dung dùng để tìm kiếm. Snapshot nghiên cứu được giữ độc lập.

## Đối soát trên EC2 ngày 17/12/2026

[Biên bản đối soát Neo4j](artist_archive_ec2_audit_2026-12-17.json) lưu mốc kiểm tra, ID và nguồn của từng mục mẫu, cùng số tài liệu và thời gian đọc của toàn bộ 224 nghệ sĩ đang có trong danh sách tạp chí trên EC2. Danh sách seed cục bộ có thêm `PER_3983`; ID này hiện chưa thuộc danh sách đang phục vụ.

Đã chạy lại lô đầu khi nạp 2.918 bài báo trên EC2. Danh sách mới của 14 Casper giữ đủ 8 bài báo và 2 video từ feed cũ, đồng thời có thêm hai bài trong cùng cửa sổ 90 ngày là `DOC_WEB_59bf584e811ac0550f1c` của Dân Trí và `DOC_WEB_c05bd3329326dfecac23` của Kênh14. `PER_0004` có kho lớn nhất với 591 bài báo và 116 video. Lượt đọc toàn bộ các trang của hồ sơ này mất khoảng 1,45 giây khi đo từ EC2. Các chỉ mục chính của Entity, Document và Evidence đều ở trạng thái ONLINE.

## Nạp tiểu sử công khai theo danh sách đang phục vụ

Đợt ngày 17/12/2026 đọc cả chín mùa, ghép dòng danh sách với ID và đúng mùa trên EC2, rồi đọc hồ sơ cá nhân được liên kết. Các trường còn thiếu ở một số hồ sơ được bổ sung từ báo chí và đài. [Dữ liệu tiểu sử đã chuẩn bị](../seeds/magazine_profile_claims_2026-12-17.csv) lưu ID, trường, giá trị, URL nguồn và ngày kiểm tra. [Báo cáo độ phủ](magazine_profile_coverage_2026-12-17.json) liệt kê các trường còn thiếu trên từng ID. Có thể lặp lại thu thập bằng JSON từ `/api/magazine/artists` và lệnh sau.

```bash
.venv/bin/python -m scripts.crawl_artist_profiles \
  --roster /tmp/radar-roster.json --checked 2026-12-17 \
  --reviewed seeds/magazine_profile_reviewed.csv \
  --claims /tmp/radar-profile-claims.csv --report /tmp/radar-profile-coverage.json
```

Giá trị ngày sinh có thể có dạng năm hoặc ngày đầy đủ. Ưu tiên đối chiếu lại với nguồn báo gốc nếu hai nguồn ghi khác nhau. Quê quán và nơi sinh được phân biệt bằng cách ghi rõ “nơi sinh” khi nguồn chỉ mô tả nơi sinh.
