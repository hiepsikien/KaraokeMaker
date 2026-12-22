# Tổ khúc hỗn hợp + phụ đề dịch tiếng Anh — Kế hoạch triển khai

Trạng thái: **Đã chốt yêu cầu, đã cập nhật theo review, chờ triển khai**  
Ngày: 2026-12-20  
Phạm vi: `karaoke/suite.py`, `karaoke/project.py`, `karaoke/render.py`,
`karaoke/background.py`, `karaoke/pipeline.py`, `karaoke/presentation.py`,
`karaoke/media.py`, `karaoke/server.py`, `karaoke/align.py`,
module dịch mới `karaoke/translate.py`, danh sách file frontend trong §5  
Bối cảnh: tổ khúc **Đại Cáo Bình Ngô** có cả chương hát có lời và chương chỉ có
nhạc; phần lời cần thêm phụ đề dịch tiếng Anh dạng tĩnh và file `.srt`.

---

## 0. Quyết định chốt

| Hạng mục | Chốt |
|---|---|
| Chế độ chương | **Cấp chương**, không còn cờ toàn tổ khúc. Mỗi chương là `Có lời` hoặc `Không lời` |
| Chương có lời | Là project `.karaoke.json` đã căn lời; dùng `lines`, `original_audio`, `instrumental_audio` |
| Chương không lời | Chỉ cần audio gốc + ảnh nền + title; **không tách vocal/instrumental, không ghép lời**; dùng file audio gốc cho chương đó |
| Chọn loại chương | Người dùng tick/chọn `Có lời` cho từng chương; thêm chương cũng chọn loại |
| Xuất tổ khúc hỗn hợp | Nếu có **ít nhất 1 chương có lời** → xuất **2 video** (`có giọng` + `không lời`). Nếu **tất cả không lời** → xuất **1 video** như hiện tại |
| Audio chương không lời | Dùng file gốc ở cả bản `có giọng` và `không lời` (vì không có vocal để tách) |
| Tương thích cũ | Tổ khúc toàn karaoke và toàn không lời cũ vẫn chạy như trước |
| Lưu bản dịch | Thêm trường `translation_en` vào từng dòng lời của project chương |
| Nguồn bản dịch | **Gemini tự dịch** lời Việt → tiếng Anh; người dùng sửa lại từng câu trong editor |
| Nút dịch tự động | **Ấn là ghi đè toàn bộ** `translation_en` hiện có của tất cả câu trong chương (kể cả câu đã sửa tay) |
| Hiển thị tiếng Anh | **Tĩnh**, nằm dưới lời Việt trong cùng dải lời; chữ nhỏ hơn, không tô màu từng từ như karaoke |
| Thời gian hiển thị | Cùng thời gian hiển thị với câu tiếng Việt tương ứng (theo cue hiển thị thực tế của renderer) |
| Phạm vi dịch | Chỉ lời hát của chương có lời; **không dịch** title/subtitle chương; không áp dụng chương không lời |
| File `.srt` | Xuất kèm **file `.srt` tiếng Anh** cùng thư mục video; một file dùng chung cho cả 2 video |
| Mốc thời gian `.srt` | Mốc thời gian của **video cuối** (đã cộng thời lượng cover, offset chương, và dùng đúng cue hiển thị của renderer) |

---

## 1. Mục tiêu và phạm vi

### 1.1. Mục tiêu

1. Một tổ khúc có thể trộn chương có lời và chương không lời theo thứ tự bất kỳ.
2. Chương không lời không cần tạo project, không cần tách/ghép lời; chỉ cần audio gốc,
   ảnh nền, title.
3. Mỗi câu lời của chương có lời có thêm bản dịch tiếng Anh:
   - Gemini dịch tự động, ghi đè toàn bộ khi bấm nút;
   - người dùng sửa tay từng câu;
   - hiển thị tĩnh dưới lời Việt trong dải lời;
   - xuất kèm `.srt` tiếng Anh khớp thời điểm hiển thị thực tế trên video.
4. Giữ nguyên hành vi tổ khúc karaoke cũ, tổ khúc toàn không lời cũ và project lẻ.

### 1.2. Không nằm trong phạm vi

- Dịch title/subtitle chương hoặc cover.
- Karaoke chạy từng từ cho bản dịch tiếng Anh.
- Dịch tự động nhiều ngôn ngữ khác ngoài tiếng Anh.
- Batch dịch toàn bộ tổ khúc trong một nút (MVP: dịch theo từng project chương;
  có thể thêm nút dịch cả tổ khúc ở P2).
- Tách audio/chương không lời từ một file dài bằng mốc start/end (chưa làm trong
  đợt này; mỗi chương không lời vẫn là một file audio).
- Chỉnh sửa translation trực tiếp trong màn hình suite (MVP sửa trong editor chương).

---

## 2. Hiện trạng và khoảng trống

### 2.1. Tổ khúc hiện tại

- `Suite` dùng cờ `instrumental_only` ở **cấp tổ khúc**.
- `validate_suite` và `compile_suite` rẽ nhánh toàn cục:
  - `instrumental_only = true`: mọi chương phải có `audio`, không có `project`.
  - `instrumental_only = false`: mọi chương phải có `project` đã căn lời.
- `_concat_audio` nhận `instrumental_only` toàn cục:
  - nếu false: ghép `original_audio` và `instrumental_audio` của từng project;
  - nếu true: chỉ ghép một track `audio`.
- `render_suite_job`:
  - nếu `instrumental_only`: xuất một video (`single_output=True`);
  - nếu không: xuất hai video `có giọng` / `không lời`.
- UI suite có checkbox `Tổ khúc không lời` toàn cục; nút thêm chương chỉ chọn
  project hoặc chỉ chọn audio tùy cờ.
- `suite-workspace.tsx::save()` đang map chapter theo whitelist
  `{ id, label, title, image, project, audio }` — sẽ **drop** field mới nếu không
  thêm `has_lyrics`.
- `suite-workspace.tsx::hydrateChapters()` đang nhận diện chương không lời bằng
  heuristic `if (chapter.audio)` — sai với chương hỗn hợp còn giữ cả `project` lẫn
  `audio` khi tick qua lại.
- `karaoke/project.py::_normalize_chapter(value, index)` / `_chapters_list(value)`
  chưa có context `instrumental_only` của suite để suy luận `has_lyrics` cho file cũ.

### 2.2. Lời, API lưu/render và editor hiện tại

- Mỗi dòng lời là dict `text`, `start`, `end`, `words`, các meta key
  (`status`, `confidence`, `chapter_id`, `chapter_start`, ...).
- `LINE_META_KEYS` trong `karaoke/media.py` quyết định field nào được giữ khi
  `normalize_edited_lines` / `write_timing`. Tuy nhiên nó chỉ copy nguyên giá trị,
  chưa chuẩn hoá kiểu/độ dài/newline.
- `karaoke/server.py::LineIn` hiện chỉ có `text, start, end, uncertain, words`.
  Pydantic v2 mặc định bỏ qua field extra → nếu không thêm `translation_en`:
  - `POST /api/jobs/{id}/timing` sẽ strip `translation_en` khi lưu project;
  - `POST /api/jobs/{id}/render` sẽ strip `translation_en` khi render, video/SRT
    không có tiếng Anh, và `_finish_render_record` còn ghi đè project bằng lines đã
    mất bản dịch.
- `POST /api/jobs/{id}/fit` gọi `fit_lines_to_voice` → `karaoke/align.py::_carry_line`
  tạo line mới qua `_line_from_words`, hiện **drop mọi meta** (`translation_en`,
  `kind`, `label`, `chapter_id`, ...). Cần preserve meta khi fit.
- `POST /api/jobs/{id}/realign` chạy lại alignment và thay toàn bộ lines → mất
  `translation_en` nếu không có cơ chế giữ/cảnh báo.
- `karaoke/render.py::_render_text_pair` chỉ dựng ảnh chữ tiếng Việt (`white` và
  `gold` cho phần đã hát); `_draw_strip` tô màu từng từ theo thời gian.
- `_fit_lyric_font_size` chọn **một cỡ chữ tiếng Việt dùng chung cho cả bài**; không
  được đưa chiều cao tiếng Anh vào fit chung.
- `_picture_identity` (`karaoke/background.py`) chưa hash `translation_en` (chỉ
  text/start/end/chapter/words). Style/typography đi qua
  `presentation_hash(presentation, typography)` nên field typography mới sẽ tự vào
  identity.
- Renderer hiển thị câu theo `_display_start` / `_display_end` (câu kế tiếp hiện ngay
  khi câu trước kết thúc nếu gap nhỏ; câu cuối kéo dài +0.7s). SRT nếu dùng
  `line.start/end` sẽ lệch với thời điểm chữ hiện trên video.
- `web/src/lib/cue.ts` mới là nơi định nghĩa `TimedLine`; `web/src/lib/types.ts` chỉ
  `import type { TimedLine } from "@/lib/cue"`.
- `splitLine()` trong `timing-editor.tsx` tạo `head`/`tail` đều bằng
  `syncLine({ ...line, words: ... })` → nếu không xử lý, cả 2 dòng đều mang nguyên
  `translation_en` cũ (nhân đôi phụ đề/SRT).
- `unique_export_names` / `unique_single_export_name` chỉ kiểm tra trùng tên video,
  chưa có tên `.srt`; tên SRT nếu bỏ profile label/role có thể trùng khi render 2
  profile trong cùng giây hoặc đã có `.en.srt` cùng stamp.
- `director._api_key` / `_post_generate` / `_extract_payload` là private; message lỗi
  `_api_key` đang nói về “phân tích ảnh”. Endpoint dịch cần allowlist model và
  không import private với thông điệp sai ngữ cảnh.

---

## 3. Yêu cầu 1 — Tổ khúc hỗn hợp

### 3.1. Mô hình dữ liệu chương

Thêm trường `has_lyrics` vào mỗi entry chương trong suite:

```json
{
  "id": "ch02",
  "label": "Chương 2",
  "title": "Đại Cáo Bình Ngô",
  "image": ".../ch02.png",
  "has_lyrics": true,
  "project": ".../chapters/02 Dai Cao Binh Ngo.karaoke.json",
  "audio": ""
}
```

```json
{
  "id": "ch03",
  "label": "Chương 3",
  "title": "Khúc dạo",
  "image": ".../ch03.png",
  "has_lyrics": false,
  "project": "",
  "audio": ".../audio/interlude.wav"
}
```

Quy tắc:

- `has_lyrics = true`:
  - bắt buộc có `project` trỏ tới project `.karaoke.json` đã căn lời;
  - `audio` nếu có thì bỏ qua;
  - dùng `lines`, `original_audio`, `instrumental_audio` của project.
- `has_lyrics = false`:
  - bắt buộc có `audio` trỏ tới file audio gốc (wav/mp3/flac/m4a/aac/ogg);
  - `project` nếu còn lưu thì bỏ qua (giữ lại để có thể tick lại mà không mất
    đường dẫn project);
  - không cần tách vocal/instrumental, không cần ghép lời;
  - dùng `audio` làm cả track `original` và `instrumental` của chương này.

**Migration / chuẩn hoá trong `karaoke/project.py`:**

- Đổi signature để truyền context suite:
  - `_normalize_chapter(value, index=0, *, legacy_instrumental_only=False)`
  - `_chapters_list(value, *, legacy_instrumental_only=False)`
- Khi chapter thiếu `has_lyrics`:
  - nếu suite đang `legacy_instrumental_only = true` → `has_lyrics = False` **luôn**
    (kể cả chapter còn sót `project`; bản cũ khi cờ tổng bật luôn render mọi chương
    bằng `audio` và bỏ qua project);
  - nếu `legacy_instrumental_only = false` → `bool(project)` (suite cũ toàn karaoke
    có project → `True`).
- Nếu chapter đã có `has_lyrics` tường minh: parse bool rõ ràng (không dùng
  `bool("false")`), giá trị tường minh thắng quy tắc legacy.
- `project_from_fields`:
  - đọc `legacy_instrumental_only` từ payload **trước khi** normalize chapters;
  - normalize chapters với context đó;
  - với `kind == "suite"`, **tự tính lại** `instrumental_only` phía server:
    `bool(chapters) and not any(has_lyrics)` (suite rỗng → `False`);
  - không tin giá trị `instrumental_only` do client gửi khi đã có chapters.
- `public_project` cũng truyền context khi normalize/copy chapters.
- `create_suite` / `save_suite` trong `server.py` dùng `project_from_fields` nên tự
  nhận giá trị `instrumental_only` đã derive; không cần logic riêng phía client.
- Giữ field `instrumental_only` để tương thích file cũ; logic
  validate/compile/render **không còn rẽ nhánh theo cờ toàn cục**, mà theo
  `has_lyrics` của từng chương.

### 3.2. Validate

`validate_suite` kiểm tra theo từng chương:

- **Chương có lời:**
  - project tồn tại, đọc được, không phải suite;
  - có `lines` đã căn;
  - timing câu/từ hợp lệ như hiện tại;
  - có `original_audio` + `instrumental_audio`;
  - có ảnh nền (`entry.image` hoặc ảnh trong project).
- **Chương không lời:**
  - có `audio` hợp lệ, `probe_duration` được;
  - có ảnh nền (`entry.image` hoặc fallback nếu có);
  - không kiểm tra `lines`, không yêu cầu project, không yêu cầu vocal/instrumental.
- Cover fallback vẫn là ảnh chương đầu tiên.
- Thông báo lỗi nêu rõ tên chương và loại chương (`có lời` / `không lời`).

### 3.3. Compile và ghép audio

`compile_suite` xây từng chapter:

- Chương có lời: giữ nguyên logic hiện tại (project + lines + ảnh + length).
- Chương không lời: tạo pseudo project nội bộ:
  ```python
  {
      "original_audio": str(audio),
      "instrumental_audio": str(audio),
      "lines": [],
      "background_images": [str(image_path)],
      "cover_image": str(image_path),
      "background_effects": [],
  }
  ```
- `lines`: chỉ lấy từ các chương `has_lyrics = true`, đã shift theo offset như hiện
  tại; chương không lời không đóng góp dòng lời. `chapter_cards` và subtitle chương
  vẫn hoạt động cho cả hai loại; chương không lời `first_lyric = None` nên title
  thu gọn theo thời gian.

**Audio:**

- `has_any_lyrics = any(chapter.has_lyrics for chapter in chapters)`.
- Track `original` luôn ghép từ `chapter.project["original_audio"]` của mọi chương
  (chương không lời dùng `audio` gốc).
- Nếu `has_any_lyrics`:
  - track `instrumental` ghép từ `chapter.project["instrumental_audio"]` của mọi
    chương; chương không lời dùng chính `audio` gốc.
  - Xuất 2 video.
- Nếu không có chương nào có lời (`has_any_lyrics = false`):
  - chỉ ghép một track như hiện tại; dùng `single_output=True`, xuất 1 video.
- `_concat_audio` cần thay tham số `instrumental_only` toàn cục bằng thông tin
  theo chương (`has_any_lyrics`/`single_track`); `_audio_hash` phải gồm:
  - chế độ một track hay hai track;
  - `has_lyrics` của từng chương;
  - đường dẫn/stat của `original_audio`/`instrumental_audio` (chương không lời
    dùng `audio` cho cả hai);
  - cache manifest phải kiểm tra lại đúng chế độ + `has_lyrics` trước khi tái sử dụng.
- **Fade biên chương — theo từng boundary:**
  - Bỏ fade 30ms tại boundary `i` khi `chapter_gap == 0` **và cả hai chương kề đều
    không lời** (`has_lyrics = false`).
  - Các boundary có liên quan chương có lời giữ fade 30ms như suite karaoke hiện tại.
  - Hệ quả: all-instrumental giữ hành vi seamless hiện tại; all-karaoke giữ fade
    hiện tại; mixed có 2 chương nhạc liền nhau cũng seamless, còn boundary giữa
    chương nhạc và chương có lời vẫn fade.
  - `_concat_track` cần nhận danh sách boundary seamless (`list[bool]` dài
    `len(inputs)-1`) thay vì một cờ bool; đầu/cuối toàn bộ tổ khúc vẫn có fade in/out.
  - Thêm test riêng cho quy tắc boundary này.

### 3.4. Xuất video

| Loại tổ khúc | Số video | Track `có giọng` | Track `không lời` |
|---|---|---|---|
| Có ít nhất 1 chương có lời | 2 | `original_audio` các chương (chương không lời dùng file gốc) | `instrumental_audio` chương có lời; chương không lời dùng file gốc |
| Tất cả chương không lời | 1 | — | File gốc các chương (như instrumental-only hiện tại) |

- `render_suite_job` chỉ rẽ nhánh theo `has_any_lyrics`:
  - `has_any_lyrics = true`: `unique_export_names(...)` (hoặc helper bundle mới) +
    `render_videos(single_output=False)`;
  - `has_any_lyrics = false`: `unique_single_export_name(...)` +
    `render_videos(single_output=True)`.
- `outputs`:
  - hỗn hợp/có lời: `{directory, vocal, instrumental, srt?, format, project, background}`;
  - toàn không lời: `{directory, single, instrumental, format, project, background}`
    (giữ alias `instrumental` để publish queue tiếp tục hoạt động).
- Không đổi logic publish; bản `có giọng`/`không lời` vẫn dùng role hiện tại.

### 3.5. UI suite

- Bỏ checkbox `Tổ khúc không lời` toàn cục; bỏ state `setInstrumentalOnly`.
- Mỗi dòng chương trong danh sách có checkbox/toggle `Có lời`:
  - tick: chương dùng project; nếu chưa có project thì mở hộp chọn project;
  - bỏ tick: chương dùng audio gốc; nếu chưa có audio thì mở hộp chọn audio;
  - **huỷ hộp chọn file** khi tick hoặc bỏ tick: giữ nguyên trạng thái cũ của
    chapter (không đổi `has_lyrics`, không xoá `project`/`audio` cũ); chỉ cập nhật
    loại chương và đường dẫn sau khi người dùng chọn file hợp lệ, tránh để lại
    chapter `has_lyrics=true` thiếu project hoặc `has_lyrics=false` thiếu audio;
  - hiển thị badge `Có lời · N câu` hoặc `Không lời`;
  - hiển thị tên project khi có lời, tên file audio khi không lời;
  - ẩn nút `Mở chương` với chương không lời; nút đổi nguồn ghi `Đổi project` /
    `Đổi audio` theo loại.
- Nút thêm chương cho chọn loại:
  - `Thêm chương có lời` → chọn project `.karaoke.json`;
  - `Thêm chương không lời` → chọn audio + ảnh.
  Có thể gộp thành một menu hai lựa chọn để gọn header.
- **Các chỗ bắt buộc sửa trong `web/src/components/suite/suite-workspace.tsx`:**
  - `save()`: whitelist map chapter phải thêm `has_lyrics` (và giữ `audio`, `project`).
    Không gửi/không phụ thuộc `instrumental_only` toàn cục.
  - `hydrateChapters()`: rẽ nhánh theo `chapter.has_lyrics`, **không** dùng
    `if (chapter.audio)`:
    - chương không lời (`has_lyrics === false`): `missing: false`, `line_count: 0`,
      `has_original: true`; không gọi `/api/suites/chapter-info`;
    - chương có lời (`has_lyrics === true`): gọi `chapter-info` như hiện tại dù
      chapter có thể còn `audio` tồn dư.
  - `readyChapters`: tính theo loại chương (có lời: có project; không lời: có audio +
    ảnh).
  - `addChapter`: chọn loại chương; tạo chapter với `has_lyrics` rõ ràng; chương tạo
    mới loại không lời thì `project: ""` và bắt buộc có `audio`; khi đổi từ có lời
    sang không lời có thể giữ `project` để tick lại (backend bỏ qua project khi
    `has_lyrics = false`).
  - `relinkChapter`: theo `has_lyrics` hiện tại để chọn project hay audio.
  - `moveChapter`: giữ nguyên object nên `has_lyrics` đi theo, không reset.
  - `badge`, panel outputs (hiển thị `srt` nếu có), workflow hints, empty state:
    cập nhật theo chương hỗn hợp, không còn khái niệm suite “toàn không lời/ có lời”.
  - `SuiteChapter` type (`types.ts`) thêm `has_lyrics?: boolean`.
- **Dashboard shortcut `/suite?new=1&instrumental=1`:**
  - Giữ nút `Tổ khúc không lời` làm tiện ích, nhưng **không** dùng làm cờ toàn cục.
  - Định nghĩa rõ: `instrumental=1` chỉ đặt lựa chọn mặc định cho lần thêm chương
    đầu tiên là `Không lời` (UI hint, không lưu thành cờ khóa); sau khi có chương,
    người dùng vẫn tick `Có lời`/`Không lời` bình thường.
  - Nếu không muốn giữ shortcut, có thể bỏ nút và param; không để trạng thái mơ hồ.
- Trong suite không cần màn hình sửa translation riêng ở MVP; mở từng chương bằng
  editor hiện tại để sửa lời/bản dịch.

### 3.6. Tương thích ngược

- Suite cũ toàn karaoke (`instrumental_only = false`, chapter có `project`):
  `has_lyrics` suy ra `true`; hành vi và 2 video không đổi.
- Suite cũ toàn không lời (`instrumental_only = true`, chapter có `audio`):
  `has_lyrics` suy ra `false`; vẫn 1 video.
- File suite cũ chưa có `has_lyrics` được migrate bởi `project_from_fields` khi
  load; server derive lại `instrumental_only` từ chapters.
- Project lẻ và chapter project không đổi schema ngoài trường bản dịch mới.

### 3.7. Làm mới lời từng chương (refresh)

- Trên mỗi dòng chương **có lời** trong màn hình tổ khúc có nút **Làm mới lời**.
- Bấm nút → gọi `POST /api/suites/chapter-info` để đọc lại project chương từ đĩa
  (không dùng cache cũ) và cập nhật vào dòng chương:
  - số câu (`line_count`), số bản dịch (`translated_count`);
  - trạng thái (`status`), `has_original`, `has_instrumental`, `missing`;
  - ảnh nền/cover mới nhất từ project, title và project path chuẩn hoá.
  - **Lưu ý:** refresh ghi đè `title` và ảnh nền đang đặt trong tổ khúc bằng dữ
    liệu mới nhất của project chương; tooltip của nút nêu rõ điều này.
- **Giữ nguyên bản dịch:** lời và `translation_en` đọc thẳng từ file chương đã lưu,
  không map lại/xoá bản dịch.
- **Không xoá cache ảnh/picture/background:** picture identity tự đổi khi nội dung
  lời đổi; ảnh/background dùng cache hiện có, không gọi cleanup.
- Sau khi làm mới, trạng thái suite được đánh dấu dirty; bấm **Lưu** hoặc **Xuất
  tổ khúc** (tự lưu trước khi render) để dùng lời mới. Render vốn đọc lại file
  project chương mỗi lần nên lần xuất sau dùng nội dung mới nhất.
- Chỉ có nút làm mới từng chương; không có nút làm mới tất cả.

---

## 4. Yêu cầu 2 — Phụ đề dịch tiếng Anh

### 4.1. Mô hình dữ liệu bản dịch

Thêm `translation_en` vào từng dòng lời của project chương:

```json
{
  "text": "Đạn pháo Pháp đã nổ ở Nam Kỳ!",
  "translation_en": "French cannons have already roared in Nam Kỳ!",
  "start": 72.39,
  "end": 75.84,
  "words": [ ... ]
}
```

- Thêm `"translation_en"` vào `LINE_META_KEYS` (`karaoke/media.py`).
- **Chuẩn hoá giá trị** (không chỉ copy raw):
  - ép về string; strip; gộp mọi khoảng trắng/newline thành một dòng cách nhau bằng
    dấu cách;
  - giới hạn độ dài (ví dụ 600 ký tự/dòng);
  - loại bỏ/escape `-->` và dòng trống khi ghi SRT để không phá format;
  - áp dụng khi `normalize_edited_lines` và `write_timing` (dùng helper chung, ví dụ
    `normalize_translation_text` trong `karaoke/media.py` hoặc `karaoke/lyrics.py`).
- `public_project`/`project_from_fields` lưu trong `lines` như các meta khác.
- **Backend API models:**
  - `karaoke/server.py::LineIn` thêm `translation_en: str = ""`.
  - `RenderRequest` dùng `list[LineIn]` nên `/api/jobs/{id}/timing` và
    `/api/jobs/{id}/render` sẽ giữ field này.
  - Kiểm tra `_finish_render_record` và `sync_project_file` không làm mất field.
- **`karaoke/align.py`:**
  - `_carry_line(source, words)` phải copy toàn bộ meta của line nguồn (tối thiểu
    `translation_en`, `kind`, `label`, `status`, `confidence`, `reference_index`,
    `chapter_id`, `chapter_start`, ... trừ `text/start/end/words`) để `fit` không
    làm mất bản dịch/meta.
  - `fit_lines_to_voice` dùng `_carry_line` nên sau khi sửa sẽ tự preserve.
- **Frontend type:**
  - `TimedLine` được định nghĩa ở **`web/src/lib/cue.ts`** (không phải
    `types.ts`); thêm `translation_en?: string` tại đây. `types.ts` chỉ import type
    này từ `cue.ts`.
- Suite `_shift_lines` deep-copy line nên tự mang `translation_en`; SRT và render
  đọc từ line đã shift.
- Dòng chưa có bản dịch: `translation_en` rỗng/không có → không hiển thị tiếng Anh,
  không có entry trong `.srt`.
- Dòng bị xoá/không được ghép (unsung/không nằm trong lines) đương nhiên không có
  bản dịch trong render.
- Dòng lặp lại (mỗi occurrence là một line riêng) có bản dịch riêng; nút dịch tự
  động dịch theo từng line hiện có.
- **Tách câu trong editor:** `splitLine()` phải **xoá `translation_en` ở cả `head`
  và `tail`** (vì câu đã tách thành 2 câu mới); không nhân đôi bản dịch cũ sang cả
  hai dòng. Người dùng có thể bấm dịch lại hoặc nhập tay.
- **Realign (`Ghép chữ lại`) — carry bản dịch ở backend trước khi ghi project:**
  - `realign_job` trong `karaoke/server.py` phải:
    1. dưới `_lock`, chụp `old_lines = copy.deepcopy(record["lines"])` trước khi
       start worker;
    2. worker chạy `align_job(prepared, log)` để có `lines` mới;
    3. gọi helper `carry_translations(old_lines, lines)` (map `translation_en` theo
       text câu đã chuẩn hoá/fold, khớp chính xác; nếu nhiều câu trùng text thì lấy
       theo thứ tự occurrence; câu không khớp để trống; không giữ bản dịch sai câu)
       **trước** `sync_project_file(prepared, lines=lines, status="aligned")`;
    4. ghi project bằng `lines` đã carry; cập nhật `record["lines"]` bằng `lines`
       đã carry.
  - Không chỉ map ở frontend sau khi nhận response, vì project file đã bị
    `sync_project_file` ghi đè mất `translation_en`.
  - UI: nếu đang có bản dịch, cảnh báo trước khi realign (bản dịch khớp text sẽ được
    giữ, câu không khớp sẽ mất). Cảnh báo phải phối hợp với `leaveIfSaved`: nếu
    editor đang dirty, xử lý dialog lưu/bỏ thay đổi hiện có trước (hoặc gộp vào một
    dialog), sau đó mới xác nhận realign — không để hai cảnh báo chồng chéo.

### 4.2. Gemini dịch tự động

Tạo module `karaoke/translate.py` (hoặc tách Gemini client dùng chung nếu gọn hơn):

```python
def translate_lines_english(
    texts: list[str],
    *,
    model: str,
    log=None,
) -> list[str]:
    """Dịch từng dòng lời Việt sang tiếng Anh; trả về đúng số dòng."""
```

- **Không import private của `director` trực tiếp nếu có thể:** tách helper Gemini
  dùng chung (ví dụ `karaoke/gemini_client.py`) hoặc bọc lại `_api_key` /
  `_post_generate` / `_extract_payload`; thông điệp lỗi phải đúng ngữ cảnh dịch
  (không nói “phân tích ảnh”).
- **Model allowlist:**
  - định nghĩa danh sách model text cho phép trong `karaoke/gemini_models.py`
    (ví dụ `TEXT_MODELS`/dùng chung `DEFAULT_GEMINI_MODEL`);
  - endpoint chỉ chấp nhận model trong allowlist (mặc định
    `DEFAULT_GEMINI_MODEL`); từ chối model lạ trước khi gọi API.
- **Batching + maxOutputTokens:**
  - chia danh sách câu thành batch (ví dụ 30–50 câu hoặc ≤ 6000 ký tự/batch) để
    tránh bị cắt output `MAX_TOKENS` ở chương dài;
  - mỗi batch gọi Gemini riêng, ghép kết quả theo đúng index;
  - **atomic:** chỉ gán `translation_en` cho toàn bộ lines khi **tất cả** batch thành
    công; nếu một batch lỗi/lệch số câu → báo lỗi, giữ nguyên toàn bộ bản dịch cũ;
  - `maxOutputTokens` đủ lớn (ví dụ 8192–32768 tùy model) và prompt yêu cầu JSON.
- **Prompt:**
  - dịch tự nhiên, ngắn gọn, phù hợp phụ đề karaoke;
  - giữ đúng thứ tự và đúng số câu, mỗi câu Việt → một câu Anh;
  - giữ tên riêng/địa danh (Nam Kỳ, Tây Tiến, Đại Cáo Bình Ngô...);
  - không thêm chú thích, không gộp/tách câu.
- **Response schema / parse:**
  - response JSON `{ "translations": ["...", "..."] }`, nhiệt độ 0;
  - kiểm tra `len(translations) == len(texts)`; nếu lệch → lỗi;
  - `_post_generate` có fallback bỏ `responseSchema` khi 400; khi đó `_extract_payload`
    đọc `candidates[0].content.parts[].text`; parse JSON như trên, nếu model trả text
    thuần thì fallback tách theo dòng (bỏ dòng trống) và vẫn yêu cầu đúng số câu;
    nếu không parse được/không đủ số câu → lỗi, không ghi đè.
- **Giới hạn request / timeout:**
  - giới hạn số dòng (ví dụ ≤ 200 dòng/request) và tổng ký tự (ví dụ ≤ 20000);
  - timeout 60–120 giây; retry 1 lần với lỗi transient/429/5xx; lỗi còn lại trả
    thông điệp tiếng Việt.
- **Riêng tư / consent:**
  - nút dịch gửi **text lời bài hát** lên Google Gemini, không gửi audio;
  - ghi rõ điều này trong UI/tooltip hoặc dùng cảnh báo/consent text phù hợp (không
    phụ thuộc `google_audio_consent` của audio); nếu thiếu API key thì báo lỗi rõ và
    vẫn cho nhập/sửa tay.
- **API mới:**
  ```http
  POST /api/translate/lines
  {
    "texts": ["câu 1", "câu 2", ...],
    "model": "gemini-3.8-flash"   // tùy chọn, phải nằm trong allowlist
  }
  → { "translations": ["...", "..."] }
  ```
- **Ghi đè:** nút dịch trong editor lấy toàn bộ `line.text` hiện tại của chương, gọi
  API trên, rồi **gán đè `translation_en` cho tất cả các dòng** (kể cả câu người dùng
  đã sửa tay trước đó). Nếu API lỗi thì giữ nguyên bản dịch cũ. Nhãn/tooltip nên ghi
  rõ “Dịch & ghi đè bản dịch hiện có”.

### 4.3. Hiển thị trong video

- Bản dịch hiển thị **tĩnh** dưới dòng tiếng Việt trong **cùng dải lời**:
  - tiếng Việt vẫn là dòng karaoke chạy từng từ như hiện tại;
  - tiếng Anh là một block chữ tĩnh bên dưới, **không** tô màu theo thời gian;
  - câu nào không có bản dịch thì layout giữ nguyên như cũ.
- **Không thay đổi cỡ chữ tiếng Việt dùng chung của cả bài:**
  - `_fit_lyric_font_size` vẫn chỉ tính theo lời tiếng Việt như hiện tại;
  - cỡ chữ tiếng Anh mặc định ~62% cỡ chữ tiếng Việt (clamp min ~20–24px theo
    profile), **fit riêng theo từng câu** (hoặc theo câu dịch dài nhất nếu muốn đồng
    nhất), tự wrap tối đa ~2 dòng và tự giảm cỡ chữ tiếng Anh nếu không đủ chỗ;
  - không để một câu dịch dài làm giảm cỡ chữ tiếng Việt của cả bài.
- Style mặc định đề xuất:
  - màu dịu `#e8e0d2` (cùng tông `subtitle_color`), cùng `shadow`/`stroke` với
    typography hiện tại;
  - thanh nền (bar) cao lên để chứa cả lời Việt + bản dịch, vẫn nằm trong chiều cao
    dải lời của profile; không làm tràn ra ngoài `strip_rect`.
- Thêm field typography tùy chọn (mặc định tự tính) để sau này chỉnh:
  - `translation_size`: `null` hoặc số px;
  - `translation_color`: mặc định `#e8e0d2`.
  - `normalize_typography` xử lý 2 field này; `presentation_hash` đã gồm typography
    nên identity tự cập nhật.
- **Countdown / interlude:**
  - trong frame countdown `_draw_countdown`, dòng Việt sắp hát được xem trước cùng
    số đếm → bản dịch tiếng Anh **cũng hiển thị ngay lúc đó** (không để lời Việt
    xuất hiện một mình trước rồi mới có tiếng Anh khi hát); vẫn áp dụng
    `reserved_bottom` để không đè subtitle chương;
  - `_draw_interlude` giữ nguyên, không có bản dịch.
- Cập nhật `_picture_identity` (`karaoke/background.py`) để hash gồm `translation_en`
  (và bump `PICTURE_BUILDER_VERSION` nếu cần) → đổi bản dịch sẽ dựng lại picture.
- Kiểm tra không đè chữ với chapter subtitle:
  - `rest_position = above_lyrics`: nằm ở band trên, không đổi;
  - `rest_position = bottom_left`: khi bar cao lên cần bảo đảm không che subtitle
    góc dưới trái (dời/co bar hoặc giới hạn chiều cao; bổ sung test).

### 4.4. Xuất file `.srt` tiếng Anh

- Tạo helper dùng chung, ví dụ trong `karaoke/srt.py` mới (hoặc `pipeline.py`):
  ```python
  write_english_srt(
      path: Path,
      lines: list[dict],
      offset: float = 0.0,
      max_end: float | None = None,
  ) -> Path | None
  ```
- **Mốc thời gian phải khớp thời điểm hiển thị thực tế trên video:**
  - tách logic tính cue hiển thị của renderer (`_display_start` / `_display_end`,
    có xét `chapter_start` và `LONG_GAP`) thành helper dùng chung (ví dụ
    `karaoke/cues.py` hoặc hàm public trong `render.py`), để renderer và SRT dùng
    cùng một nguồn;
  - mỗi entry SRT dùng đúng `[display_start, display_end]` của câu + `offset`
    (`cover_duration` của project/suite; suite đã shift theo chương);
  - câu kế tiếp hiện ngay khi câu trước kết thúc nếu gap nhỏ; câu cuối kéo dài
    +0.7s — SRT phản ánh đúng như vậy;
  - **clamp theo thời lượng video:** `display_end` (nhất là câu cuối +0.7s) không
    được vượt quá tổng thời lượng video (`cover_duration + thời lượng audio/song +
    outro`; lấy từ `result.background.total_frames / fps` hoặc helper tương đương).
    Clamp `end = min(end, max_end)`, `start = max(0.0, start)`; nếu sau clamp
    `end <= start` thì bỏ entry khỏi SRT;
  - nếu dòng được xem trước trong countdown:
    - dòng thường sau gap dài: window bắt đầu từ `line.start - COUNTDOWN`;
    - dòng đầu chương (`chapter_start`) **luôn** có countdown (khi có chapter range):
      bắt đầu từ `max(chapter_start, line.start - COUNTDOWN)` để không lùi sang
      chương trước; nếu intro ngắn hơn 5s thì countdown bắt đầu ngay khi chương bắt
      đầu;
    - SRT dùng cùng window này để khớp thời điểm chữ xuất hiện trên video;
    - `display_end` của dòng cuối chương trước bị cap theo thời điểm countdown của
      dòng đầu chương sau (không để +0.2s hold chồng lấn khi `chapter_gap = 0` và
      intro ngắn); renderer và SRT dùng cùng cap này;
  - nếu có câu không có translation: không tạo entry, nhưng vẫn cần giữ đúng timing
    của các câu có translation.
- Nội dung:
  - chỉ lấy các line có `translation_en` không rỗng;
  - mỗi entry: số thứ tự, `HH:MM:SS,mmm --> HH:MM:SS,mmm`, text tiếng Anh;
  - chuẩn hoá text SRT: một dòng, không dòng trống, xử lý `-->` để không phá format;
  - nếu không có entry nào → không tạo file (trả `None`).
- **Tên file chống trùng:**
  - tạo helper tên file dùng chung trong `pipeline.py`, ví dụ
    `resolve_export_names(output_dir, stem, fmt, profile_id, single_output=...)`
    trả về bộ tên video + `srt_name`, dùng chung stamp/suffix (gồm cả profile label);
  - khi chọn suffix phải kiểm tra sự tồn tại của cả video lẫn `.en.srt` để không
    ghi đè file SRT cũ (kể cả khi render 2 profile trong cùng giây);
  - `unique_export_names` / `unique_single_export_name` hiện có có thể giữ làm
    wrapper tương thích hoặc mở rộng để dùng helper mới.
  - ví dụ tên: `Tên tổ khúc (dọc) 20261220-153000.en.srt` (một file dùng cho cả 2
    video cùng bundle); project lẻ tương tự.
- **Xử lý lỗi ghi SRT:**
  - ghi SRT sau khi video đã render xong; nếu lỗi I/O thì chỉ log cảnh báo, **không
    làm fail video**; bỏ `outputs["srt"]`.
- Tích hợp:
  - `render_job`: ghi SRT nếu có bản dịch, truyền `max_end` từ thời lượng video
    render (gồm cover/outro); `outputs["srt"]`.
  - `render_suite_job`: ghi SRT từ `prepared["lines"]` sau shift, truyền `max_end`
    từ `result.background.total_frames / fps`; một file dùng chung cho bản
    `có giọng` và `không lời`; `outputs["srt"]`.
  - thêm `srt?: string` vào kiểu `Outputs` frontend; UI hiển thị tên/link file `.srt`.
- Publish/YouTube: file `.srt` chỉ nằm cùng thư mục xuất; upload phụ đề ngoài nếu
  cần (không đưa vào upload video tự động trong MVP).

### 4.5. Editor: nhập và sửa bản dịch

Trong `web/src/lib/cue.ts` và `web/src/components/timing-editor.tsx`:

- `TimedLine` thêm `translation_en?: string`.
- Trong phần chi tiết câu đang chọn (dưới các ô từ tiếng Việt) thêm ô nhập:
  - label `Phụ đề tiếng Anh`;
  - bind vào `line.translation_en`;
  - sửa là `markDirty()` như các thay đổi khác; lưu theo project hiện tại.
- Thêm nút trên thanh công cụ/đầu editor:
  - `Dịch tiếng Anh bằng Gemini` (hoặc `Dịch tự động`), tooltip ghi rõ ghi đè;
  - trạng thái `Đang dịch…`, disable khi `locked`/đang dịch;
  - bấm → gọi `POST /api/translate/lines` với `lines.map(l => l.text)`;
  - thành công → gán `translation_en` cho tất cả các dòng (ghi đè toàn bộ), mark
    dirty, toast thông báo;
  - lỗi → toast lỗi, giữ nguyên dữ liệu hiện tại.
- **Các thao tác làm đổi lines trong editor:**
  - `cloneLines`/`syncLine` đã spread `...line` nên giữ `translation_en`;
  - `splitLine()` phải **xoá `translation_en` ở cả head và tail** (không nhân đôi);
  - realign (`Ghép chữ lại`): backend `realign_job` tự carry bản dịch theo text đã
    fold trước khi `sync_project_file` (xem §4.1); frontend chỉ cảnh báo nếu đang có
    bản dịch, phối hợp với `leaveIfSaved` (lưu/bỏ thay đổi trước rồi mới xác nhận
    realign); response trả về `lines` đã có `translation_en` khớp;
  - `fit` phía server preserve meta nhờ sửa `_carry_line`; editor nhận lines mới từ
    response nên cần đảm bảo `translation_en` có trong response.
- Bản nháp `sessionStorage`/draft trong editor tự mang `translation_en` vì là field
  của line.
- (Tùy chọn P2) panel danh sách toàn bộ câu + ô bản dịch để nhập nhanh; MVP vẫn sửa
  được từng câu trong chi tiết câu.

---

## 5. Danh sách file / hàm dự kiến

### Backend

- `karaoke/media.py`
  - thêm `"translation_en"` vào `LINE_META_KEYS`;
  - helper chuẩn hoá translation (string, strip, gộp newline, giới hạn độ dài,
    xử lý `-->`).
- `karaoke/project.py`
  - `_normalize_chapter(value, index, *, legacy_instrumental_only=False)`;
  - `_chapters_list(value, *, legacy_instrumental_only=False)`;
  - `project_from_fields` / `public_project`: thêm `has_lyrics`, migrate legacy,
    server derive `instrumental_only` từ chapters khi `kind == "suite"`;
  - không đổi cấu trúc `lines` ngoài `translation_en`.
- `karaoke/suite.py`
  - validate/compile theo `has_lyrics` từng chương;
  - `_concat_audio` / `_audio_hash` theo track từng chương + hash có `has_lyrics`
    và chế độ track;
  - `_concat_track` nhận boundary seamless theo từng cặp chương (cả hai không lời +
    `chapter_gap == 0`);
  - `render_suite_job`: rẽ nhánh 2 video nếu có chương có lời, 1 video nếu toàn
    không lời; gọi ghi `.srt` và đưa `srt` vào outputs.
- `karaoke/pipeline.py`
  - `render_job`: ghi `.srt` nếu có bản dịch; `outputs["srt"]`;
  - helper tên file dùng chung cho video + `.en.srt` (chống trùng cả 2 loại file).
- `karaoke/srt.py` (mới) hoặc helper trong `pipeline.py`:
  - `write_english_srt(path, lines, offset=0.0)`;
  - helper tính display window dùng chung với renderer (hoặc đặt trong
    `karaoke/cues.py` mới).
- `karaoke/cues.py` (mới, nếu tách): `display_windows(lines)` /
  `_display_start` / `_display_end` public dùng cho cả `render.py` và `srt.py`.
- `karaoke/translate.py` (mới): `translate_lines_english(...)`, batching atomic,
  validate response, retry, limit request.
- `karaoke/gemini_client.py` (mới hoặc tách từ `director.py`): wrapper Gemini
  public cho text translation (API key, `_post_generate`, parse payload, lỗi ngữ
  cảnh dịch) để không import private.
- `karaoke/gemini_models.py`: allowlist model text (`TEXT_MODELS` hoặc dùng
  `DEFAULT_GEMINI_MODEL`).
- `karaoke/server.py`
  - `LineIn` thêm `translation_en: str = ""` (bắt buộc cho `/timing` + `/render`);
  - endpoint `POST /api/translate/lines` (validate allowlist model, giới hạn request);
  - `create_suite` / `save_suite` để `project_from_fields` derive
    `instrumental_only` từ chapters (không tin client);
  - `realign_job`: chụp `old_lines` trước worker; sau `align_job` gọi
    `carry_translations(old_lines, lines)` **trước** `sync_project_file`; cập nhật
    `record["lines"]` bằng lines đã carry;
  - output/render record giữ `srt`.
- `karaoke/align.py`
  - `_carry_line` preserve toàn bộ meta của line nguồn (`translation_en`, `kind`,
    `label`, `chapter_id`, ...);
  - helper `carry_translations(old_lines, new_lines)`: map `translation_en` theo text
    đã fold, khớp chính xác, xử lý trùng theo thứ tự occurrence, câu không khớp để
    trống.
- `karaoke/render.py`
  - layout dòng tiếng Anh tĩnh dưới lời Việt;
  - fitter tiếng Anh theo từng câu, không đổi fit tiếng Việt;
  - hiển thị translation cả trong countdown (frame countdown đã vẽ lời Việt xem
    trước) và tôn trọng `reserved_bottom`;
  - dùng helper display window chung với SRT.
- `karaoke/background.py`
  - `_picture_identity` gồm `translation_en`;
  - (nếu cần) bump `PICTURE_BUILDER_VERSION`.
- `karaoke/presentation.py`
  - `translation_size`, `translation_color` trong `DEFAULT_TYPOGRAPHY` và
    `normalize_typography`.

### Frontend

- `web/src/lib/cue.ts`
  - `TimedLine.translation_en?: string` (đây mới là nơi định nghĩa `TimedLine`).
- `web/src/lib/types.ts`
  - `SuiteChapter.has_lyrics?: boolean`;
  - `Outputs.srt?: string`;
  - typography type thêm `translation_size`/`translation_color` nếu dùng UI.
  - (Không đặt `TimedLine` ở đây; chỉ re-export/import từ `cue.ts` như hiện tại.)
- `web/src/components/suite/suite-workspace.tsx`
  - bỏ checkbox toàn cục; thêm tick `Có lời` từng chương;
  - `save()` whitelist thêm `has_lyrics`;
  - `hydrateChapters()` rẽ nhánh theo `has_lyrics`, không theo `chapter.audio`;
  - `readyChapters`, `addChapter`, `relinkChapter`, `moveChapter`, badge, outputs
    (kể cả `srt`), workflow hints, empty state;
  - xử lý `instrumental=1` là default hint cho lần thêm chương đầu (không phải cờ
    toàn cục) hoặc bỏ param nếu bỏ shortcut.
- `web/src/components/timing-editor.tsx`
  - ô `translation_en` từng câu;
  - nút `Dịch tiếng Anh bằng Gemini` (ghi đè toàn bộ), trạng thái loading/lỗi;
  - `splitLine()` xoá `translation_en` ở cả hai phần;
  - realign: cảnh báo phối hợp `leaveIfSaved`; bản dịch đã được backend carry
    trong response (không map lại ở frontend);
  - hiển thị `outputs.srt` nếu có.
- (Tùy chọn) `web/src/components/dashboard.tsx`: cập nhật/bỏ shortcut
  `instrumental=1` theo quyết định ở §3.5.
- (Tùy chọn) `web/src/components/presentation-settings.tsx`: chỉnh cỡ/màu bản dịch
  nếu mở UI typography.

---

## 6. Thứ tự triển khai

### Phase 1 — Tổ khúc hỗn hợp (backend)

1. Thêm `has_lyrics` vào chapter schema + migration legacy (truyền context vào
   `_normalize_chapter`/`_chapters_list`); server derive `instrumental_only` từ
   chapters.
2. Sửa `validate_suite` và `compile_suite` theo từng chương.
3. Sửa `_concat_audio` / `_concat_track` / `_audio_hash` / manifest cho track hỗn hợp
   và seamless theo boundary.
4. Sửa `render_suite_job` rẽ nhánh 2 video / 1 video.
5. Test suite mixed, legacy, audio hash/cache, boundary fade.

### Phase 2 — Dữ liệu bản dịch + Gemini + API

1. Thêm `translation_en` vào line schema, `LINE_META_KEYS`, chuẩn hoá helper,
   frontend `TimedLine` (`cue.ts`).
2. Thêm `translation_en` vào `server.py::LineIn`; test round-trip qua `/timing` và
   `/render`; sửa `_carry_line` preserve meta cho `/fit`; thêm
   `carry_translations` và gọi trong `realign_job` **trước** `sync_project_file`.
3. Viết `karaoke/translate.py` (+ Gemini client/allowlist) và endpoint
   `/api/translate/lines`; batching atomic, validate số câu, retry, giới hạn request,
   thông điệp lỗi đúng ngữ cảnh + ghi chú gửi text lên Google.
4. Test prompt/response/validate số dòng/batch lỗi/không ghi đè khi lỗi/allowlist;
   test realign giữ bản dịch trong project file và `record["lines"]`.

### Phase 3 — Render tiếng Anh + SRT

1. Layout chữ tiếng Anh tĩnh dưới lời Việt, fit tiếng Anh theo câu, không đổi fit
   tiếng Việt, hiển thị cả trong countdown; tránh đè subtitle chương.
2. Cập nhật `_picture_identity`.
3. Tách helper display window dùng chung; helper `write_english_srt` (có `max_end`
   clamp); helper tên file video+SRT chống trùng; tích hợp `render_job` và
   `render_suite_job`; xử lý lỗi ghi SRT không fail video.
4. Test render/identity/SRT timing (cover offset, chapter shift, countdown,
   consecutive lines, last line +0.7s clamp theo thời lượng video), tên file không
   trùng.

### Phase 4 — Frontend

1. Suite UI tick `Có lời`, thêm chương 2 loại, badge, save whitelist, hydrate theo
   `has_lyrics`, output `.srt`, xử lý shortcut dashboard.
2. Timing editor ô translation + nút Gemini ghi đè; splitLine xoá translation;
   realign cảnh báo phối hợp `leaveIfSaved` (backend carry translation); hiển thị
   `.srt`.
3. `npx tsc --noEmit` + `next build`.

### Phase 5 — Kiểm thử tổng hợp

1. Chạy toàn bộ Python tests.
2. Smoke render tổ khúc hỗn hợp 2 chương có lời + 1 chương không lời:
   - 2 video xuất ra đúng track;
   - tiếng Anh hiện dưới lời Việt;
   - `.srt` có mốc thời gian khớp video (gồm cover + offset chương + display cue).
3. Smoke suite toàn không lời: 1 video, không có `.srt`.
4. Kiểm tra project cũ load/save không đổi hành vi; lưu/render từ editor giữ
   `translation_en`.

---

## 7. Test plan / tiêu chí chấp nhận

### 7.1. Tổ khúc hỗn hợp

- [ ] Suite có 1 chương có lời + 1 chương không lời compile được; timeline/ảnh/title
      đúng thứ tự; lines chỉ từ chương có lời, đã shift offset.
- [ ] Validate báo lỗi rõ khi chương `has_lyrics=true` thiếu project/lines hoặc
      chương `has_lyrics=false` thiếu audio/ảnh.
- [ ] Audio hỗn hợp: track `original` lấy `project.original_audio` cho chương có lời
      và `audio` gốc cho chương không lời; track `instrumental` tương tự với
      `project.instrumental_audio`; chương không lời giống nhau ở cả hai track.
- [ ] `has_any_lyrics=true` → `render_suite_job` gọi `render_videos` với 2 tên output
      (không single); `has_any_lyrics=false` → 1 video (`single_output=True`).
- [ ] Hash audio/manifest phân biệt suite thường / instrumental / mixed; đổi
      `has_lyrics` của một chương làm đổi hash và không dùng lại cache sai.
- [ ] Fade boundary: mixed có 2 chương không lời kề nhau + `gap=0` → không fade ở
      boundary đó; boundary dính chương có lời → vẫn fade; all-instrumental/all-karaoke
      giữ hành vi cũ.
- [ ] Migration: suite cũ không có `has_lyrics` load đúng theo `instrumental_only`
      cũ; `instrumental_only=true` + chapter còn sót `project` vẫn cho
      `has_lyrics=false`; server derive lại `instrumental_only` từ chapters khi lưu.
- [ ] Lưu/hydrate UI qua API: `has_lyrics` không bị mất trong `save()`; chương có
      cả `project` và `audio` tồn dư vẫn hydrate đúng theo `has_lyrics`.
- [ ] Huỷ hộp chọn file khi tick/bỏ tick `Có lời` giữ nguyên trạng thái cũ của
      chapter (không tạo chương thiếu project/audio).
- [ ] Suite cũ toàn karaoke vẫn ra 2 video; suite cũ toàn instrumental vẫn ra 1 video.

### 7.2. Bản dịch tiếng Anh

- [ ] `translation_en` được **chuẩn hoá và giữ** qua `normalize_edited_lines`,
      save/load project, `write_timing`, draft editor, `_shift_lines` của suite.
- [ ] `translation_en` round-trip qua `server.py::LineIn` / `POST /api/jobs/{id}/timing`
      và `/render` (không bị Pydantic strip; `_finish_render_record` không ghi đè mất).
- [ ] `fit_lines_to_voice` / `_carry_line` giữ `translation_en` và các meta khác.
- [ ] `splitLine()` xoá `translation_en` ở cả head và tail (không nhân đôi).
- [ ] Realign: carry ở backend trước `sync_project_file`; project file đã lưu và
      `record["lines"]` sau realign đều giữ bản dịch khớp text; câu không khớp để
      trống; UI cảnh báo phối hợp với `leaveIfSaved` không chồng chéo dialog.
- [ ] `translate_lines_english` batch đúng, trả đúng số câu; một batch lỗi/lệch/parse
      lỗi → không ghi đè bất kỳ bản dịch cũ nào; model ngoài allowlist bị từ chối;
      lỗi API có thông điệp đúng ngữ cảnh dịch.
- [ ] Nút dịch trong editor ghi đè toàn bộ `translation_en` (kể cả câu đã sửa tay)
      đúng như yêu cầu; sau đó sửa tay được và lưu.
- [ ] Câu có `translation_en` hiển thị tiếng Anh tĩnh dưới lời Việt trong dải lời;
      tiếng Việt vẫn chạy từng từ; câu không có bản dịch giữ layout cũ.
- [ ] Cỡ chữ tiếng Việt dùng chung của cả bài không bị giảm bởi một câu dịch dài;
      tiếng Anh tự wrap/giảm cỡ riêng để không tràn khỏi `strip_rect`, không đè
      chapter subtitle `bottom_left`/`above_lyrics`.
- [ ] Countdown hiển thị bản dịch tiếng Anh cùng lời Việt xem trước; không có
      tình trạng lời Việt hiện một mình rồi tiếng Anh mới xuất hiện khi hát.
- [ ] Đổi `translation_en` làm đổi picture identity (không dùng cache picture cũ).
- [ ] `.srt` tiếng Anh:
  - [ ] chỉ có câu có bản dịch, text sạch (không newline rỗng, không `-->`);
  - [ ] thời gian dùng đúng display window của renderer + `cover_duration` + offset
        chương; khớp thời điểm chữ hiện trên video (kể cả câu liền nhau, câu cuối
        +0.7s, gồm cả giai đoạn countdown xem trước nếu có);
  - [ ] entry cuối bị clamp theo tổng thời lượng video (cover + song + outro);
        entry không còn `end > start` sau clamp bị bỏ;
  - [ ] định dạng `HH:MM:SS,mmm --> HH:MM:SS,mmm`, UTF-8;
  - [ ] một file dùng chung cho 2 video của suite; `outputs.srt` được lưu;
  - [ ] tên file không đè khi render 2 profile khác nhau trong cùng giây hoặc đã
        có `.en.srt` cùng stamp;
  - [ ] lỗi ghi `.srt` không làm fail video đã render xong;
  - [ ] không tạo file nếu không có bản dịch hoặc tổ khúc toàn không lời.
- [ ] Không áp dụng dịch cho title/subtitle chương; chương không lời không có entry
      `.srt`.

### 7.3. Hồi quy

- [ ] Toàn bộ Python tests pass.
- [ ] `npx tsc --noEmit` và `next build` pass.
- [ ] Project/tổ khúc cũ không có `translation_en` render giống hệt trước.

---

## 8. Ghi chú / rủi ro

- **`LineIn` là điểm mất dữ liệu nghiêm trọng nhất:** Pydantic bỏ field extra; bắt
  buộc thêm `translation_en` vào `LineIn` **trước khi** làm UI/nút dịch, nếu không
  mọi thao tác lưu/render từ editor sẽ âm thầm xoá bản dịch. Phải có test round-trip
  qua `/api/jobs/{id}/timing` + `/render`.
- **`_carry_line` khi fit:** fit tạo line mới; nếu không copy meta, bấm fit cũng mất
  bản dịch. Sửa `_carry_line` preserve meta là bắt buộc.
- **Tách câu / realign:** tách câu phải xoá bản dịch ở cả 2 phần; realign phải
  carry bản dịch ở **backend** trước `sync_project_file` (không chỉ map ở frontend),
  cảnh báo UI phối hợp với `leaveIfSaved`; không để bản dịch cũ gắn sai câu.
- **Chiều cao dải lời:** dải lời hiện có `strip_rect` cố định (280px ở các profile
  16:9). Không được đưa chiều cao tiếng Anh vào fit cỡ tiếng Việt dùng chung; chỉ
  giảm/wrap cỡ tiếng Anh theo từng câu. Cần test với câu Việt 2 dòng + tiếng Anh
  2 dòng và với chapter subtitle `bottom_left`.
- **SRT khớp video:** phải dùng chung display window với renderer, không dùng
  `line.start/end` thô; dòng được xem trước trong countdown (kể cả dòng đầu chương)
  có window bắt đầu từ countdown/clamped chapter start và bản dịch hiển thị cùng
  lời Việt trong frame đó; entry cuối phải clamp theo tổng thời lượng video
  (cover + song + outro) và bỏ nếu `end <= start`.
- **Tên file `.srt`:** dùng helper tên dùng chung, kiểm tra cả `.en.srt` khi chọn
  suffix; lỗi ghi SRT chỉ log warning, không fail video.
- **Gemini dịch:** chỉ gửi text, không gửi audio; cần API key hiện có; allowlist model
  text; batching atomic; parse cả fallback khi bỏ `responseSchema`; không import
  private của `director` với message sai ngữ cảnh; ghi rõ người dùng khi bấm dịch là
  gửi lời bài hát (text) lên Google Gemini. Không có key vẫn phải cho nhập/sửa tay.
- **Ghi đè:** hành vi đã chốt là ấn nút là ghi đè toàn bộ bản dịch của chương; nên
  ghi rõ trên nút/tooltip (ví dụ “Dịch & ghi đè bản dịch hiện có”) để tránh bất ngờ.
- **Migrate `has_lyrics`:** phải truyền context suite vào `_normalize_chapter` /
  `_chapters_list` và derive `instrumental_only` phía server; legacy
  `instrumental_only=true` luôn cho `has_lyrics=false` (kể cả chapter còn sót
  `project`), legacy `false` mới suy ra `bool(project)`.
- **Huỷ hộp chọn file:** khi tick/bỏ tick `Có lời` mà huỷ chọn file thì giữ nguyên
  trạng thái cũ của chương, không để chương thiếu project/audio.
- **Dashboard shortcut:** `instrumental=1` chỉ là default hint cho lần thêm chương
  đầu hoặc bỏ hẳn nút/param; không giữ cờ toàn cục gây kỳ vọng sai.
- **SRT và video:** một `.srt` dùng chung cho 2 video vì hai bản có cùng mốc thời
  gian; nếu sau này 2 bản có timeline khác nhau thì mới tách file.
