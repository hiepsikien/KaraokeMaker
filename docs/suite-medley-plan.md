# Tổ khúc nhiều chương — kế hoạch triển khai

Tài liệu này chốt hướng làm cho tính năng **Tổ khúc** (suite/medley): nhiều bài/chương
ghép thành một bản hoàn chỉnh, có cover và title chung, mỗi chương có ảnh nền riêng,
title chương xuất hiện rồi thu gọn thành subtitle.

Đây là bản kế hoạch để code. Khi có mâu thuẫn với các tài liệu cũ, các quyết định
trong §0 và §4 của tài liệu này được ưu tiên.

---

## 0. Quyết định chốt

| Hạng mục | Chốt |
|---|---|
| Kiến trúc | Tổ khúc là **lớp director** ghép các dự án chương; không viết lại renderer |
| Đơn vị chương | Mỗi chương là một `.karaoke.json` bình thường, tạo/sửa bằng flow hiện tại |
| Tham chiếu | Suite **tham chiếu project path**, không lưu inline toàn bộ dữ liệu chương |
| Cover/title chung | Dùng cover card hiện tại của suite; mỗi chương có ảnh nền riêng |
| Title chương | Overlay alpha ngắn, **không đẩy lùi audio**; subtitle persistent là layer riêng |
| Title → subtitle | Title giữ nguyên khi thu gọn; crossfade sang subtitle ~0.15–0.2s cuối |
| Title xuất hiện | `fade` mặc định; thêm `slide_left`, `slide_right`, `rise`, `zoom` |
| Vị trí subtitle | Cho chọn cả 2: `bottom_left` (mặc định) và `above_lyrics` |
| Audio chuyển chương | `acrossfade` cùng thời lượng với hình để giữ sync |
| Thu gọn title | Khi line đầu tiên bắt đầu **hoặc** sau thời gian thiết kế, tùy chọn |
| Chuyển chương | Mặc định `book` (`xfade=horzopen`, 0.7s); thêm `fade`, `slide`, `cut` |
| Timeline tổng | **Không làm**; sửa từng chương trong editor hiện tại |
| Nhập chương | MVP dùng project chương đã có; batch import để P2 |
| Profile | Dùng `RenderProfile` hiện tại; test chính 16:9, các profile khác sau |
| Hệ thời gian | `song_time` (0 = sau cover) cho lines/timeline; `picture_time = cover_duration + song_time` cho overlay/card/waveform |
| Layer compositing | background → waveform → text strip (lời + subtitle chương) → chapter card trên cùng |
| Đường dẫn MVP | **Tuyệt đối** như app hiện tại; copy/move thư mục phải relink. Portable path để P2 |
| Render suite | `render_suite_job` riêng; **không gọi `render_job`/`sync_project_file`** cho suite |

### 0.1. Đã sửa sau review

- Tách `song_time` và `picture_time`; card dùng `picture_start` có cộng cover.
- Sửa layer compositing: waveform → text strip (lời + subtitle) → card trên cùng.
- `above_lyrics` dùng top band, không vẽ vào canvas strip hiện tại.
- Sửa gap audio: `gap_after` chỉ cho `N-1` ranh giới.
- Bỏ `hold`; `collapse_after` là tổng thời gian từ `t0`, đã gồm fade-in.
- Bỏ tuyên bố portable; MVP dùng absolute path và yêu cầu relink khi copy/move.
- Suite dùng `render_suite_job`, không dùng `render_job`/`sync_project_file`.
- `recent_projects` ẩn project được suite tham chiếu; hỗ trợ thêm `kind="chapter"`.
- Thêm `grant_suite_paths` cho access đệ quy.
- Validate chapter/image/line trước khi render; không để background tự lọc ảnh thiếu.
- Thêm collision check title/waveform; per-chapter lyric font size.
- Chapter card cache dùng content hash + `CHAPTER_CARD_VERSION`.
- Bỏ field trùng (`preset` lưu, `subtitle`, `source_audio`); thêm auto-fit title.
- Thêm `schema_version` cho manifest.
- Bổ sung test cover offset, gap, top band, compositing, access, font size.
- **Chốt 2026-11-30:** title → subtitle crossfade 0.15–0.20s cuối.
- **Chốt 2026-11-30:** title entrance `fade` mặc định + `slide_left`, `slide_right`, `rise`, `zoom`.
- **Chốt 2026-11-30:** chuyển chương `book` mặc định (`horzopen`), thêm `fade`, `slide`, `cut`; audio `acrossfade`; mặc định `0.7s`.

---

## 1. Mục tiêu và phạm vi

### 1.1. Mục tiêu MVP

- Tạo một tổ khúc từ nhiều chương đã căn lời.
- Có cover chung, title chung, artist chung.
- Mỗi chương có ảnh nền riêng.
- Vào chương mới:
  - title chương xuất hiện lớn;
  - sau khi vào lời hoặc sau thời gian thiết kế, thu nhỏ thành subtitle;
  - subtitle nằm ở góc dưới trái (mặc định) hoặc vùng subtitle trên dải lời.
- Ghép audio gốc và instrumental thành hai track liền mạch.
- Xuất đúng hai video như hiện tại: `(có giọng)` và `(không lời)`.
- Sửa lời/timing từng chương bằng editor hiện tại; xuất lại tổ khúc không phải căn lại.

### 1.2. Không nằm trong MVP

- Timeline tổng để sửa lời tất cả chương trong một màn hình.
- Batch import thư mục và tự tách/căn lời hàng loạt.
- Page-turn sách thật bằng mask/3D; P1 dùng `horzopen` xấp xỉ.
- Override typography/presentation riêng cho từng chương.
- Chuyển cảnh bằng AI/generative video.
- Đóng gói toàn bộ chapter project vào một file duy nhất.

### 1.3. Dữ liệu test

Thư mục:

```text
/Users/andynguyen/Downloads/Audio/Songs/Cổ Nguyệt Đường
  Mov 1 - Hồ Tây Trôi Bóng Nguyệt.wav   218.40s
  Mov 2 - Mực đơm hoa.wav               103.92s
  Mov 3 - Tri Âm Cổ Nguyệt.wav          222.36s
  Mov 4 - Sương Lạnh Trăng Chao.wav      257.60s
  Mov 5 - Cổ Nguyệt Đường Xưa.wav       214.80s
```

Tổng audio: **1017,08 giây (~16:57)**.

Lưu ý: 5 file hiện chỉ có audio, chưa có lời và chưa tách stem. Trước khi test
karaoke thật cần:

1. Tạo 5 dự án chương bằng flow hiện tại.
2. Nhập lời cho từng chương.
3. Tách vocal/instrumental và căn lời.

Có thể test phần hình bằng một chương ngắn (`Mov 2`, 1:44) trước.

---

## 2. Kiến trúc tổng thể

```text
Suite project (kind = "suite")
  ├── shared: title, artist, cover, output profile, typography, effects
  └── chapters[]:
        ├── chapter project 01.karaoke.json
        ├── chapter project 02.karaoke.json
        └── ...

Suite compiler
  ├── load chapter projects
  ├── probe durations
  ├── concat original audio
  ├── concat instrumental audio
  ├── shift lyrics timings
  ├── build background timeline
  ├── build chapter cards
  └── prepared
        ↓
render_videos()  (dùng lại pipeline hiện tại)
        ↓
hai video (có giọng / không lời)
```

Điểm cốt lõi: **không có renderer thứ hai**. Suite compiler tạo ra đúng cấu trúc
`prepared` mà `render_videos` đang cần, chỉ thêm vài trường mới:

- `background_timeline`
- `chapters`
- `chapter_cards`

Các phần còn lại — lyric strip, waveform, cover, outro, overlay effects, profile —
dùng nguyên bản.

---

## 3. Mô hình dữ liệu

### 3.1. File suite

Suite là một `.karaoke.json` có `kind: "suite"`, để dashboard, open, recent projects
và save dùng lại được.

```json
{
  "version": 3,
  "kind": "suite",
  "status": "draft",
  "title": "Cổ Nguyệt Đường",
  "artist": "Andy Nguyen",
  "cover_line": "",
  "cover_image": ".../cover.png",
  "cover_duration": 5.0,
  "output_profile": "landscape_1080p",
  "output_dir": ".../Cổ Nguyệt Đường",
  "chapter_gap": 0.0,
  "transition_mode": "book",
  "transition_duration": 0.7,
  "chapter_card": {
    "enter_position": "subtitle",
    "rest_position": "bottom_left",
    "collapse_trigger": "lyrics_or_time",
    "collapse_after": 2.5,
    "collapse_duration": 0.65,
    "fade_in": 0.45,
    "enter_animation": "fade",
    "title_size": 120,
    "subtitle_size": 34,
    "subtitle_format": "{label} · {title}",
    "title_color": "#fff4dc",
    "subtitle_color": "#e8e0d2",
    "shadow": true,
    "stroke": 0
  },
  "presentation": {},
  "typography": {},
  "background_effects": [],
  "overlay_effects": [],
  "waveform": {},
  "chapters": [
    {
      "id": "ch01",
      "label": "Chương 1",
      "title": "Hồ Tây Trôi Bóng Nguyệt",
      "image": ".../ch01.png",
      "project": ".../chapters/01 Hồ Tây....karaoke.json"
    }
  ],
  "outputs": null
}
```

Quy ước:

- `version` tăng lên `3`; project cũ không có `kind` được hiểu là `"song"`.
- `chapters` chỉ lưu tham chiếu và metadata hiển thị.
- `lines`, `lyrics`, `original_audio`, `vocal_audio`, `instrumental_audio` của suite
  không dùng để render; compiler lấy từ chapter project.
- `presentation.cover` và `presentation.outro` dùng chung cho suite.
- `typography`, `overlay_effects`, `waveform` dùng chung cho toàn tổ khúc.
- `background_effects` của suite có thể merge từ chapter project theo `image_path`.
- `transition_mode`: `book` (mặc định) | `fade` | `slide` | `cut`.
- `transition_duration`: mặc định `0.7` giây, clamp `0.3–1.5`.
- `chapter_card` không có `preset` và `hold`.
  - `preset` chỉ là helper UI; khi lưu chỉ ghi các trường canonical.
  - `collapse_after` là **tổng thời gian từ `t0`**, đã bao gồm `fade_in`.
  - `enter_animation`: `fade` (mặc định) | `slide_left` | `slide_right` | `rise` | `zoom`.
  - `fade_in` là thời gian xuất hiện title, mặc định `0.45` giây.
- Chapter chỉ có `label`, `title`, `image`, `project`.
  - Không có `subtitle` riêng; subtitle hiển thị suy ra từ `subtitle_format`.
  - Không có `source_audio`; audio lấy từ chapter project.
  - `image` là **override 1 ảnh/chương**. Nếu rỗng, fallback ảnh đầu tiên trong
    chapter project; MVP không xoay nhiều ảnh trong một chương.

### 3.2. Chapter project

Mỗi chương là project hiện tại, thêm metadata để dashboard không hiện nhầm:

```json
{
  "kind": "chapter",
  "parent_suite": ".../Cổ Nguyệt Đường.karaoke.json",
  "original_audio": "...",
  "vocal_audio": "...",
  "instrumental_audio": "...",
  "cover_image": "...",
  "lines": [],
  "background_effects": [],
  "presentation": {},
  "typography": {}
}
```

Quy ước:

- Project cũ không có `kind` là `"song"`.
- MVP **không tự sửa** chapter project khi thêm vào suite. `recent_projects()` đọc
  các file suite và **ẩn mọi project được tham chiếu**, nên dashboard chỉ còn suite
  và các bài độc lập. Cách này tránh mutate file của người dùng.
- `kind="chapter"` + `parent_suite` vẫn được hỗ trợ nếu sau này muốn đánh dấu,
  nhưng không bắt buộc cho MVP.
- `presentation`, `typography` của chapter bị suite override khi render; vẫn giữ
  trong chapter để mở bằng editor hiện tại không lỗi.
- **Đường dẫn trong chapter project vẫn là tuyệt đối** như app hiện tại.
  Copy/move thư mục sẽ hỏng reference; MVP yêu cầu relink.

### 3.3. Thư mục xuất

```text
Cổ Nguyệt Đường/
  Cổ Nguyệt Đường.karaoke.json        # suite
  cover.png
  chapters/
    01 Hồ Tây....karaoke.json
    02 Mực đơm hoa.karaoke.json
    03 Tri Âm....karaoke.json
    04 Sương Lạnh....karaoke.json
    05 Cổ Nguyệt Đường Xưa.karaoke.json
  .karaoke-media/
    suite/
      merged-original.wav
      merged-instrumental.wav
      manifest.json
    chapter-cards/
      ch01.mov
      ch02.mov
      ...
    backgrounds/
    pictures/
```

Lý do đặt chapter project trong thư mục suite: dễ quản lý và backup cùng nhau.
**Không có nghĩa là copy/move là chạy ngay**: project đang lưu path tuyệt đối cho
audio, ảnh, output. MVP ghi rõ copy/move cần relink. Portable path (relative hoặc
bundle media) là P2.

Nếu chapter project bị mất, suite báo “thiếu chương” và cho relink.

### 3.4. Artifact manifest

`manifest.json` trong `.karaoke-media/suite/` dùng để cache:

```json
{
  "schema_version": 1,
  "audio_hash": "...",
  "original": ".../merged-original.wav",
  "instrumental": ".../merged-instrumental.wav",
  "chapters": [
    {
      "id": "ch01",
      "audio_start": 0.0,
      "audio_end": 218.4,
      "visual_start": 0.0,
      "visual_end": 218.4,
      "gap_after": 0.0
    }
  ]
}
```

`audio_hash` tính từ `schema_version`, danh sách `(path, size, mtime, duration)`,
`chapter_gap`, sample rate/channel đích. Khi bất kỳ thứ nào đổi, manifest và merged
audio được dựng lại.

Khi chapter list, duration, gap hoặc audio file hash đổi, `audio_hash` đổi và
compiler dựng lại merged audio.

---

## 4. Hành vi tiêu đề chương

Đây là phần cần chốt kỹ vì ảnh hưởng trực tiếp đến cảm giác “vào chương”.

### 4.1. Hai preset trong màn tạo tổ khúc

Màn tạo tổ khúc cho chọn preset; preset chỉ là helper UI, **không lưu vào JSON**.
Khi lưu chỉ ghi các trường canonical bên dưới.

| Preset UI | `enter_position` | `rest_position` |
|---|---|---|
| `Subtitle → góc dưới trái` (mặc định) | `subtitle` | `bottom_left` |
| `Center → góc dưới trái` | `center` | `bottom_left` |

Advanced:

- `enter_position`: `subtitle` (mặc định) hoặc `center`.
  - `subtitle`: title lớn xuất hiện ngay trên dải lời.
  - `center`: title lớn xuất hiện giữa khung.
- `rest_position`: `bottom_left` (mặc định) hoặc `above_lyrics`.
- `collapse_trigger`:
  - `lyrics_or_time` (mặc định): line đầu tiên bắt đầu **hoặc** đủ
    `collapse_after` giây, cái nào đến trước.
  - `lyrics`: chỉ thu gọn khi line đầu tiên bắt đầu.
  - `time`: chỉ thu gọn sau `collapse_after` giây.
- `collapse_after`: mặc định `2.5` giây, tính **từ `t0`**, đã bao gồm `fade_in`.
- `collapse_duration`: mặc định `0.65` giây.
- `fade_in`: thời gian title xuất hiện, mặc định `0.45` giây.
- `enter_animation`:
  - `fade` (mặc định): mờ dần tại chỗ.
  - `slide_left`: chạy vào từ trái sang phải.
  - `slide_right`: chạy vào từ phải sang trái.
  - `rise`: trồi lên từ dưới.
  - `zoom`: phóng nhẹ từ `0.75×` lên `1×`.
- `title_size`, `subtitle_size`: px ở profile 1080p; profile khác scale theo.
- `subtitle_format`: `"{label} · {title}"`, `"{label}"`, `"{title}"`.

Không có `hold` riêng. Nếu cần giữ title lâu hơn, tăng `collapse_after`; nếu
`collapse_trigger=lyrics` thì `collapse_after` không dùng.

Như vậy đáp ứng cả hai yêu cầu:

1. Title lớn xuất hiện tại vùng subtitle (preset mặc định).
2. Có option thu gọn xuống góc dưới trái; vẫn giữ option dừng ở vùng subtitle
   (`rest_position=above_lyrics`).

Auto-fit:

- Title và subtitle phải tự thu nhỏ hoặc wrap nếu rộng quá `frame_width * 0.86`
  (trừ safe area).
- Title tối thiểu `36px` ở 1080p; subtitle tối thiểu `20px`.
- Nếu title vẫn quá dài sau khi thu nhỏ, wrap tối đa 2 dòng.
- Portrait dùng cùng logic với `profile.width`.

### 4.2. Timeline animation

Mọi mốc dưới đây dùng **`song_time`** (0 = sau cover). Khi đưa vào ffmpeg
overlay, phải cộng `cover_duration`; xem §5.0.

Gọi:

- `t0` = `visual_start` của chương trong `song_time`.
- `first_lyric` = `start` của line đầu tiên trong chương (đã dịch offset).
- `t_collapse` = thời điểm bắt đầu thu gọn.

Công thức:

```text
nếu trigger = lyrics:
    t_collapse = first_lyric
nếu trigger = time:
    t_collapse = t0 + collapse_after
nếu trigger = lyrics_or_time:
    t_collapse = min(first_lyric, t0 + collapse_after)

t_collapse = max(t_collapse, t0 + fade_in + 0.2)
t_collapse = min(t_collapse, chapter_visual_end)
```

`collapse_after` là tổng thời gian từ `t0`; không cộng thêm `fade_in` lần nữa.

Các pha:

1. **Entrance** `[t0, t0 + fade_in]`
   - title lớn xuất hiện theo `enter_animation`:
     - `fade`: alpha 0 → 1 tại `enter_position`;
     - `slide_left`: `x` từ ngoài trái → `enter_position`;
     - `slide_right`: `x` từ ngoài phải → `enter_position`;
     - `rise`: `y` từ dưới lên `enter_position`;
     - `zoom`: size từ `0.75×` → `1×`, alpha 0 → 1.
   - easing `easeOutCubic`; `fade_in` là thời lượng entrance.
2. **Hold** `[t0 + fade_in, t_collapse - collapse_duration]`
   - giữ title lớn.
   - nếu khoảng này âm, bỏ qua và rút ngắn collapse.
3. **Collapse** `[t_collapse - collapse_duration, t_collapse]`
   - title giữ nguyên nội dung, nội suy `size`, `x`, `y` từ vị trí lớn sang
     vị trí subtitle.
   - dùng easing `easeInOutCubic`.
   - **không đổi text ngay khi bắt đầu collapse**.
   - 0.15–0.20s cuối: crossfade title → subtitle tại đúng vị trí subtitle.
   - frame cuối của card phải khớp pixel với subtitle persistent.
4. **Persistent subtitle** `[t_collapse, chapter_visual_end]`
   - layer subtitle riêng (text strip hoặc overlay), không nằm trong card.
   - fade out 0.25s cuối chương (P2; MVP cắt thẳng).

Nếu `first_lyric < t0` do dữ liệu lỗi, clamp về `t0`.

Nếu chương ngắn hơn animation tối thiểu, nén animation xuống còn tối thiểu
`0.8s`; nếu vẫn không đủ, chỉ hiện subtitle.

### 4.3. Vị trí

Toạ độ tính theo `RenderProfile`, không hard-code 1920×1080.

**Title lớn — `enter_position=subtitle`:**

```text
x = frame_width / 2
y = strip_top - title_size * 0.9
anchor = center
```

**Title lớn — `enter_position=center`:**

```text
x = frame_width / 2
y = frame_height * 0.42
anchor = center
```

**Subtitle — `bottom_left`:**

```text
x = safe_left + 48
y = strip_top + strip_height - subtitle_size - 18
anchor = left
```

**Subtitle — `above_lyrics`:**

```text
x = frame_width / 2
y = strip_top - subtitle_size - 28
anchor = center
```

`above_lyrics` **không thể vẽ trực tiếp vào canvas strip hiện tại**. Canvas strip
chỉ cao `strip_height` và được overlay tại `strip_top`; toạ độ âm sẽ bị cắt.

Cách làm đúng: mở rộng text layer thành một “top band”.

```text
band_height = max(subtitle_size + 36, 64)
text_canvas_height = strip_height + band_height
text_overlay_y = strip_top - band_height
lyric_bar_y = band_height
```

- `bottom_left`: `band_height = 0`, canvas giữ nguyên.
- `above_lyrics`: canvas cao thêm `band_height`; subtitle nằm trong band.
- `_frame_at`, `_draw_strip`, `_draw_countdown`, `_draw_interlude` phải nhận
  `y_offset = band_height` để vẽ lời đúng chỗ.
- `_overlay_text` overlay text layer tại `strip_top - band_height`, không phải
  `strip_top`.
- Vẫn giữ `TEXT_FPS`; không stream full-frame 17 phút.

Ghi chú:

- `bottom_left` nằm trong dải lời, góc dưới trái, trên vùng an toàn đáy.
- Nếu lyric bar cao (câu nhiều dòng), subtitle có thể chạm bar. Khi đó:
  - giảm subtitle size;
  - hoặc đẩy subtitle xuống sát đáy strip;
  - hoặc bật scrim nhỏ phía sau subtitle.
- `above_lyrics` có thể chạm waveform nếu waveform đang bật. Kiểm tra collision
  với `_waveform_rect`; nếu chạm, đẩy subtitle lên trên waveform 8px.
- Title lớn (`enter_position=subtitle`) có thể chạm waveform ở vùng `y ≈ strip_top - 100`.
  Cần collision check; nếu chạm, tạm ẩn waveform trong lúc card chạy hoặc đẩy
  title lên trên. MVP ưu tiên **ẩn waveform trong thời gian card** để tránh chồng.

### 4.4. Cách render

Title card:

- Là clip alpha ngắn, chứa title lớn / đang thu gọn; ở 0.15–0.20s cuối có
  crossfade sang subtitle để frame cuối khớp subtitle persistent.
- Không chứa ảnh nền; subtitle persistent vẫn do text layer vẽ.
- Kích thước full frame, fps = `profile.fps`.
- Codec: PNG trong `.mov` (`-c:v png -pix_fmt rgba`) để giữ alpha và nén tốt
  vì phần lớn frame là trong suốt.
- Cache theo **content hash**, không theo path:
  - `CHAPTER_CARD_VERSION`;
  - title, label, format, style, trigger, `enter_animation`, sizes, colors, font settings;
  - profile;
  - duration/fps.
- `card_hash` này phải được đưa vào `_picture_identity`. Nếu chỉ đưa path
  `ch01.mov`, đổi title nhưng path không đổi sẽ dùng lại picture cũ.
- Overlay vào picture bằng ffmpeg. `picture_start` = `cover_duration + song_start`:

```text
[card]setpts=PTS-STARTPTS+picture_start/TB[cardN]
[base][cardN]overlay=0:0:enable='between(t,picture_start,picture_end)':eof_action=pass[base]
```

Subtitle persistent:

- Không tạo clip dài 17 phút.
- Là layer riêng, vẽ trong text layer (`_frame_at`) **sau lyric bar**:
  - `bottom_left`: trong text canvas hiện tại;
  - `above_lyrics`: trong top band đã mở rộng.
- Chỉ bắt đầu vẽ từ `t_collapse`; trước đó card đang giữ title.
- Cache raster subtitle theo chapter + style; composite mỗi frame rất nhẹ.
- Vì text layer đã được stream sẵn, không thêm input full-frame.

Thứ tự compositing (quan trọng):

```text
background
  → waveform (nếu có)
  → text strip: lyric bar + persistent subtitle chương
  → chapter card (title lớn / đang thu gọn)  ← trên cùng
  → mux audio
```

Lý do:

- Hiện tại waveform đang overlay **trước** text (`render.py`), nên giữ nguyên.
- Nếu card đặt trước text, bar lời (alpha ~196) sẽ che subtitle `bottom_left`,
  gây “pop” khi persistent subtitle xuất hiện.
- Đặt card sau text giúp title luôn đọc được. Card kết thúc đúng `t_collapse`;
  persistent subtitle bắt đầu cùng lúc với cùng style/vị trí nên không giật.
- Trong lúc card chạy, subtitle persistent **không vẽ** để tránh trùng.
- Card có thể đè lên lyric bar một chút trong 2–3s đầu; nếu khó đọc, bật scrim
  sau title hoặc dời title lên cao hơn.

Test bắt buộc: chụp frame tại `t_collapse - 1/30`, `t_collapse`,
`t_collapse + 1/30`; ba frame phải khớp vị trí/size/màu subtitle.

### 4.5. Ranh giới chương

Khi biên dịch, mỗi line được gắn metadata trong bộ nhớ:

```python
{
  "chapter_id": "ch01",
  "chapter_start": True  # chỉ line đầu tiên
}
```

Không cần lưu metadata này vào file chapter.

`render.py` dùng `chapters` range để:

- Không hiện countdown 5-4-3-2-1 cho line đầu tiên của chương.
- Không hiện lời chương sau trước `chapter_start`.
- Không sinh interlude “Nhạc dạo” ở ranh giới chương; title card thay thế.
- Kết thúc line cuối chương đúng `chapter_audio_end`, không bleed sang chương sau.

---

## 5. Biên dịch timeline

### 5.0. Quy ước thời gian

Phải tách tuyệt đối hai hệ:

| Hệ | 0 bắt đầu ở | Dùng cho |
|---|---|---|
| `song_time` | Sau cover | `lines`, `chapter.audio_start/end`, `background_timeline`, `manifest`, `chapter_visual_end` |
| `picture_time` | Frame đầu video (gồm cover) | ffmpeg `enable`, `setpts`, overlay card, waveform, `_overlay_text` raw frame index |

Quan hệ:

```text
picture_time = cover_duration + song_time
picture_start = cover_duration + chapter.visual_start
picture_end   = cover_duration + chapter.visual_end
```

Hiện trạng code:

- `_mux` delay audio bằng `adelay = cover_duration`.
- `_overlay_text` tính `song_time = index / TEXT_FPS - cover_duration`.
- `_frame_at` nhận `song_time`.
- Waveform đang dùng `between(t, cover_duration, ...)`.

Vì vậy:

- Không được dùng `chapter.visual_start = 0.0` trực tiếp làm `start` cho card
  overlay; nếu làm vậy title chương 1 sẽ hiện **trong cover**.
- `chapter_cards` phải lưu cả `song_start/song_end` và
  `picture_start/picture_end`.
- `background_timeline` dùng `song_time`; cover là segment riêng phía trước do
  `_plan_background` thêm vào, không nằm trong timeline.
- Test bắt buộc: cover 5s, card chương 1 chỉ xuất hiện từ `picture_time = 5.0`.

### 5.1. Thời lượng chương

Với mỗi chapter project:

```text
length = max(probe_duration(original), probe_duration(instrumental))
```

Nếu lệch quá 1.5s, log cảnh báo như `prepare_job` hiện tại.

`gap_after[i]` chỉ tồn tại **giữa** các chương:

```text
gap_after[i] = chapter_gap nếu i < n-1
gap_after[i] = 0           nếu i = n-1
```

Audio start/end (`song_time`):

```text
audio_start[0] = 0
audio_end[i]   = audio_start[i] + length[i]
audio_start[i+1] = audio_end[i] + gap_after[i]
```

Visual start/end (`song_time`):

- MVP `chapter_gap = 0`: `visual_start = audio_start`, `visual_end = audio_end`.
- Nếu `chapter_gap > 0`, gap thuộc về **chương kế tiếp**:
  - `visual_start[0] = 0`
  - `visual_start[i+1] = audio_end[i]`
  - `visual_end[i] = visual_start[i+1]` cho chương không phải cuối
  - `visual_end[n-1] = audio_end[n-1]`
  - title card chương kế tiếp chạy trong gap.
  - background chương trước kết thúc tại `visual_start[i+1]`.

Kiểm tra tổng:

```text
tổng audio = sum(length) + (n-1) * gap
tổng visual = sum(visual_end - visual_start) = tổng audio
```

Không được pad `gap` cho chương cuối.

### 5.2. Ghép audio

Tạo hai file:

- `merged-original.wav`
- `merged-instrumental.wav`

Filter:

```text
[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,
     atrim=0:LENGTH,apad=whole_dur=LENGTH+gap_after_0[a0]
...
[a0][a1]...concat=n=N:v=0:a=1[out]
```

Chi tiết:

- Pad **đúng** `LENGTH + gap_after[i]`; chương cuối `gap_after=0`.
- Pad cả original và instrumental về cùng `LENGTH` để hai track luôn khớp.
- Nếu file ngắn hơn `LENGTH`, pad silence; nếu dài hơn, trim.
- Thêm fade 10–30ms ở đầu/cuối mỗi chapter để tránh click; không phải crossfade.
- Dùng `pcm_s16le` WAV cho dễ debug; có thể đổi FLAC nếu dung lượng lớn.
- Cache theo hash của danh sách `(path, size, mtime, duration, gap_after)`.
- Test 3 chương, gap 2s: tổng audio = `L1+L2+L3+4s`, không phải `+6s`.

### 5.3. Dịch lời

Với mỗi chương:

```python
for line in chapter.lines:
    shifted = copy(line)
    shifted["start"] += audio_start
    shifted["end"] += audio_start
    for word in shifted["words"]:
        word["start"] += audio_start
        word["end"] += audio_start
    add chapter metadata
```

Sau đó:

- Sort lại toàn bộ theo `start`.
- `normalize_edited_lines` vẫn dùng được; metadata `chapter_id`/`chapter_start`
  cần nằm trong `LINE_META_KEYS` nếu muốn đi qua hàm này.
- Không ghi `lines` đã ghép vào suite file; chỉ dùng trong bộ nhớ.

Validation trước khi dịch:

- `line.start >= 0`, `line.end <= chapter_length` (cho phép dư tối đa `0.25s`).
- Nếu line cuối vượt quá `chapter_length`, báo lỗi kèm `chapter.label` và line
  text; không tự cắt âm thầm, trừ khi có option `clamp_chapter_lines`.
- Word cuối không vượt `line.end` quá `0.25s`.
- Nếu chapter không có line nào, báo lỗi chặn xuất.

Font size theo chương:

- `_fit_lyric_font_size` hiện chọn **một size chung cho toàn bài**. Với suite
  17 phút, một câu dài ở chương 3 sẽ làm nhỏ lời mọi chương.
- Giải pháp: nhóm lines theo `chapter_id`, gọi `_fit_lyric_font_size` cho từng
  nhóm, lưu `font_size_by_chapter`.
- `_render_text_pair` nhận `font_size` của chương tương ứng.
- `_draw_strip` không đổi vì mỗi layout đã có bitmap/box riêng.
- Test: một chương có câu rất dài, các chương khác phải giữ size riêng.
- Nếu muốn đơn giản hơn cho MVP, có thể giữ một size chung và ghi rõ trade-off,
  nhưng mặc định chọn per-chapter vì chất lượng hình.

### 5.4. Background timeline

Thêm vào `prepared`:

```python
background_timeline = [
    {
        "chapter_id": "ch01",
        "image": ".../ch01.png",
        "start": 0.0,       # song_time, sau cover
        "end": 218.4,
        "frames": 6552
    },
    ...
]
```

`start`/`end` dùng `song_time`; cover nằm ngoài timeline. `frames` tính từ
cumulative time:

```text
start_frame = round(start * fps)
end_frame   = round(end * fps)
frames      = end_frame - start_frame
```

Với slot cuối, gán `end_frame = song_frames` để tổng frame khớp tuyệt đối.

Validation trước khi vào `_plan_background`:

- Tất cả `image` phải tồn tại; **không để `_plan_background` tự lọc ảnh thiếu**
  vì sẽ làm timeline lệch chương mà không báo.
- Nếu `chapter.image` rỗng, fallback ảnh đầu tiên trong chapter project; nếu
  chapter project cũng không có ảnh, báo lỗi kèm label chương.
- Tổng `frames` phải bằng `song_frames`; lệch quá 1 frame thì điều chỉnh slot
  cuối và log.
- Timeline `start/end` phải tăng dần, không overlap (trừ P2 crossfade).

Trong `background.py`:

- `_plan_background`:
  - nếu có timeline, dựng `order`/`slots` từ timeline;
  - mỗi slot dùng đúng `frames`;
  - ảnh motion/asset được chia thành chunk tối đa `image_frames` để tái dùng
    cache hiện tại, hoặc render đủ dài nếu chấp nhận cache lớn.
- `_build_background_impl`:
  - thay vòng lặp round-robin bằng timeline slots;
  - vẫn dùng `_resolve_segment`, `_static_segment`, `_asset_segment`;
  - vẫn trim/pad frame bằng `encode_video`.
- Identity:
  - thêm timeline (image hash, start/end/frames, chapter id) vào base payload;
  - bump `BACKGROUND_BUILDER_VERSION`.
- Nếu không có timeline, giữ nguyên hành vi cũ.

### 5.5. Background effects

- Merge `background_effects` từ tất cả chapter project, key theo `image_path`.
- Nếu suite có effect riêng cho cùng ảnh, suite thắng.
- Chỉ giữ effect của ảnh thực sự nằm trong timeline.
- Overlay effects và ambient audio dùng chung cho toàn tổ khúc.

### 5.6. Chapter cards

Sau khi có timeline, compiler sinh card cho từng chương:

```python
chapter_cards = [
    {
        "chapter_id": "ch01",
        "path": ".../ch01.mov",
        "card_hash": "sha256:...",       # content hash, không phải path
        "song_start": 0.0,               # song_time, visual_start
        "song_end": 2.5,                 # = collapse_at
        "picture_start": 5.0,            # cover_duration + song_start
        "picture_end": 7.5,              # cover_duration + collapse_at
        "enter_position": "subtitle",
        "rest_position": "bottom_left",
        "collapse_at": 2.5,              # song_time, đã tính trigger
        "title": "Hồ Tây Trôi Bóng Nguyệt",
        "label": "Chương 1"
    }
]
```

- Title card bắt đầu tại `picture_start`, không phải `song_start`.
- `song_end = collapse_at`; card dài `collapse_at - visual_start`, **không cố định
  2.5s**. Với `trigger=lyrics`, card có thể kéo dài tới line đầu tiên.
- `card_hash = hash(CHAPTER_CARD_VERSION, title, label, style, profile, duration, fps)`.
- Card được tạo bởi module mới `karaoke/chapter_cards.py`.
- Persistent subtitle không nằm trong `chapter_cards`; nó là dữ liệu cho text
  layer: `subtitle_start = collapse_at`, `subtitle_end = visual_end`.
- Nếu `chapter_gap > 0`, `song_start` là `visual_start` (bắt đầu trong gap) và
  audio thực bắt đầu muộn hơn; card đã tính theo `visual_start`.

### 5.7. Gọi render

`render_videos` nhận thêm:

```python
background_timeline=...
chapters=...
chapter_cards=...
chapter_card_style=...
font_size_by_chapter=...
```

Các tham số cũ giữ nguyên. `render_job` cho single song không đổi.

**Suite không gọi `render_job`.**

- `render_job` hiện gọi `save_timing_file` và `sync_project_file` với toàn bộ
  `lines` đã ghép. Nếu dùng lại, suite sẽ ghi 17 phút lời vào file và có thể
  làm rơi `kind`/`chapters`.
- Viết `render_suite_job` riêng:
  - gọi `render_videos`;
  - lưu `outputs` + `status` cho suite bằng `save_suite_project`;
  - không lưu merged lines;
  - không gọi `sync_project_file` trừ khi nó đã kind-aware.
- Nếu muốn tái dùng `sync_project_file`, phải thêm branch `kind == "suite"` và
  tuyệt đối không ghi `lines` đã ghép.

`_picture_identity` phải include:

- `chapter_cards[*].card_hash` (content hash);
- `chapter_card_style`;
- chapter ranges + `collapse_at`;
- `font_size_by_chapter`;
- `background_timeline` gián tiếp qua `background.hash`.

Nếu không, sửa title/subtitle/style mà picture cache vẫn dùng bản cũ.

---

## 6. Chuyển cảnh

### 6.1. Hiện trạng

- Bản MVP đang cắt thẳng giữa chương.
- Chưa có overlap audio; chỉ có fade 10–30ms trong từng chapter để tránh click.
- Title card chương mới bắt đầu tại `visual_start` (`picture_start = cover_duration + visual_start`).

### 6.2. Thiết kế đã chốt cho P1

Cấu hình suite:

```json
{
  "transition_mode": "book",
  "transition_duration": 0.7
}
```

| Mode | Cách làm | Cảm giác |
|---|---|---|
| `book` (mặc định) | `xfade=transition=horzopen` | Mở từ giữa sang hai bên, gần kiểu mở sách |
| `fade` | `xfade=transition=fade` | Mờ dần / tan dần |
| `slide` | `xfade=transition=slideleft` | Trang mới trượt vào |
| `cut` | Không xử lý | Giữ cắt thẳng cũ |

- `transition_duration` mặc định `0.7s`, clamp `0.3–1.5s`.
- Audio dùng `acrossfade=d=D:c1=tri:c2=tri` cùng thời lượng để giữ sync.
- Có thể thêm option audio `cut` nếu về sau thấy crossfade làm mất tiếng đầu chương.

### 6.3. Cách triển khai

Không đổi renderer lời/card. Transition áp lên **picture và audio đã render xong**:

1. Render picture + audio như hiện tại (hard cut).
2. Cắt picture tại `cover_duration + chapter.start` cho từng chương.
3. Nối các đoạn picture bằng `xfade` theo `transition_mode`.
4. Cắt audio tại `chapter.audio_start`, nối bằng `acrossfade` cùng `D`.
5. Picture và audio cùng ngắn đi `(N-1) * D`, nên vẫn sync.
6. Mux hai audio đã transition với picture đã transition như cũ.

Lý do chọn cách này:

- Tái dùng toàn bộ background/picture cache hiện có.
- Không phải sửa timing/card/lyric trong lúc render.
- Title card, subtitle, lyric cũng được transition theo picture; cảm giác liền mạch.
- Nếu `xfade` lỗi, fallback cắt thẳng và log rõ.

Module dự kiến: `karaoke/transitions.py`

```text
normalize_transition_mode()
normalize_transition_duration()
apply_chapter_transitions(picture, original, instrumental, chapters,
                          cover_duration, mode, duration, work, log)
```

`render_videos` nhận thêm:

```python
transition_mode="book"
transition_duration=0.7
```

Sau bước render picture, gọi `apply_chapter_transitions`; thay `picture`,
`original_audio`, `instrumental_audio` bằng bản đã transition trước khi mux.

### 6.4. Lưu ý về gap và timing

- MVP transition giả định `chapter_gap = 0` là chính.
- Nếu `chapter_gap > 0`:
  - picture dùng `visual_start` (bắt đầu trong gap);
  - audio dùng `audio_start` (sau gap);
  - cả hai cùng ngắn `D` nhưng transition bắt đầu lệch nhau. Cần test riêng.
- Có thể tạm quy ước: nếu `chapter_gap > 0` và mode khác `cut`, hoặc:
  - fallback cắt thẳng, hoặc
  - chỉ cho phép `fade`/`cut`.
- Tổng video ngắn hơn bản gốc `(N-1) * D`. Ghi rõ trong UI/log.

### 6.5. P2 — page-turn thật

`horzopen` chỉ là xấp xỉ “mở sách”. Nếu cần hiệu ứng lật trang thật:

- Tạo mask/page shape bằng Pillow hoặc `xfade=expr`;
- hoặc dựng transition clip riêng với gradient bóng trang;
- có thể thêm mode `page_turn` sau khi P1 ổn định.

Không làm trong P1 để tránh tăng độ phức tạp và thời gian render.

---

## 7. Tái sử dụng code

| Nhu cầu | Thành phần | Cách dùng |
|---|---|---|
| Tạo/sửa chương | `pipeline.prepare_job`, `align_job`, `project.save_project` | Mỗi chương là project bình thường |
| Mở/sửa lời | `maker-form`, `timing-editor` | Mở `/project?project=...` |
| Tách stem | `separate_runner`, `mix` | Chạy trong chapter project |
| Ảnh nền/effect | `background.py`, `living.py`, `particles.py` | Thêm timeline, giữ nguyên segment cache |
| Cover | `media.make_cover`, `_cover_segment` | Suite cover |
| Outro | `presentation.outro`, `_outro_segment` | Suite outro |
| Lời karaoke | `render.py::_draw_strip` | Giữ nguyên; thêm subtitle layer/top band + font size theo chương |
| Countdown/interlude | `render.py::cue_at`, `interlude_ranges` | Thêm boundary guard |
| Waveform | `waveform.py` | Dùng merged instrumental |
| Profile | `profiles.py` | Áp dụng cho suite |
| Dashboard/recent | `project.py::recent_projects` | Thêm `kind`, `chapter_count`; **ẩn chapter** |
| Access | `access.py::grant_project_paths` | Thêm `grant_suite_paths` đệ quy |
| Job/progress | `server.py`, `web/src/lib/jobs.ts` | Dùng lại job store, nhưng `render_suite_job` riêng |

---

## 8. Thay đổi code dự kiến

### 8.1. Backend

**`karaoke/project.py`**

- `PROJECT_VERSION = 3`.
- `empty_project()` thêm:
  - `"kind": "song"`
  - `"chapters": []`
  - `"chapter_gap": 0.0`
  - `"chapter_card": {...}`
  - `"transition_mode": "book"`
  - `"transition_duration": 0.7`
- `project_from_fields()`:
  - normalize `kind` (`song` | `suite` | `chapter`);
  - normalize `parent_suite`;
  - normalize `chapters`;
  - normalize `chapter_card`;
  - normalize `transition_mode`/`transition_duration`;
  - suite không cần `lines`.
- `public_project()` trả thêm các trường trên.
- `recent_projects()` trả `kind`, `chapter_count`; **ẩn project được suite tham chiếu**
  và ẩn `kind="chapter"` nếu có.
- `load_project()` nhận diện suite/chapter; suite không yêu cầu `lines`.
- `save_project()` không được làm rơi `kind`/`chapters`/`parent_suite`.

**`karaoke/suite.py` (mới)**

- `SUITE_KIND = "suite"`, `CHAPTER_KIND = "chapter"`.
- `normalize_chapter(payload)`.
- `normalize_chapter_card(payload)`.
- `load_chapters(suite) -> list[dict]`.
- `validate_suite(suite) -> list[str]`:
  - project tồn tại;
  - lines không rỗng;
  - original + instrumental tồn tại;
  - image tồn tại (sau fallback);
  - line end không vượt chapter length;
  - trả lỗi kèm `chapter.label`.
- `probe_chapter_lengths(chapters)`.
- `concat_audio(chapters, gap, cache_dir, log) -> (original, instrumental, manifest)`.
  - dùng `gap_after[i]`, chương cuối không pad gap.
- `build_timeline(chapters, gap, fps) -> (timeline, chapter_ranges)`.
  - tách `audio_start/end` và `visual_start/end`;
  - trả `chapter_cards` với `song_start` và `picture_start`;
  - chapter ranges phải có `audio_start`/`audio_end` cho transition.
- `shift_lines(chapter, offset)`.
- `merge_background_effects(chapters, suite)`.
- `font_size_by_chapter(lines, profile, typography)`.
- `compile_suite(suite, output_dir, profile, log) -> prepared`.
- `render_suite_job(suite, log, progress)`:
  - gọi `render_videos`;
  - **không** gọi `render_job`/`sync_project_file`;
  - lưu `outputs`/`status` bằng `save_suite_project`;
  - không ghi merged lines.
- `save_suite_project(suite, *, outputs=None, status=None)`:
  - save trực tiếp, không đi qua `sync_project_file`;
  - giữ nguyên `kind`, `chapters`, `chapter_card`.
- `grant_suite_paths(suite)` hoặc gọi helper trong `access.py`.

**`karaoke/chapter_cards.py` (mới)**

- `CHAPTER_CARD_VERSION` bump khi đổi animation.
- `normalize_card_style(payload)`:
  - thêm `enter_animation` (`fade` | `slide_left` | `slide_right` | `rise` | `zoom`);
  - `fade_in` là thời lượng entrance.
- `card_identity(chapter, style, profile)` — content hash.
- `render_chapter_card(chapter, style, profile, destination, log)`:
  - entrance theo `enter_animation`;
  - title giữ nguyên khi collapse;
  - crossfade sang subtitle 0.15–0.20s cuối.
- `draw_persistent_subtitle(...)` — helper cho `render.py`.
- `title_layout(...)`, `subtitle_layout(...)`.
- `top_band_height(style, profile)` — 0 hoặc `max(subtitle_size + 36, 64)`.
- Auto-fit/wrap title/subtitle.

**`karaoke/transitions.py` (mới)**

- `TRANSITION_MODES = ("book", "fade", "slide", "cut")`.
- `normalize_transition_mode()`, `normalize_transition_duration()`.
- `apply_chapter_transitions(picture, original_audio, instrumental_audio,
  chapters, cover_duration, mode, duration, work, log)`.
- Cắt picture/audio tại chapter boundaries; nối bằng `xfade`/`acrossfade`.
- Trả picture/audio đã transition; fallback hard cut nếu lỗi.

**`karaoke/background.py`**

- `BackgroundPlan` thêm `timeline` và `chapter_ranges`.
- `_plan_background()` nhận `background_timeline`; **không tự lọc ảnh thiếu**
  khi timeline được cung cấp.
- `_build_background_impl()` dùng timeline slots.
- `base_payload` thêm timeline.
- Bump `BACKGROUND_BUILDER_VERSION`.
- `PICTURE_BUILDER_VERSION` bump nếu identity đổi.

**`karaoke/render.py`**

- `_overlay_text` thêm:
  - `chapter_cards`
  - `chapters`
  - `chapter_card_style`
  - `font_size_by_chapter`
- Filter graph:
  - waveform trước text như hiện tại;
  - text layer sau waveform;
  - card inputs overlay **sau** text.
- `_frame_at` thêm subtitle chương; hỗ trợ `y_offset` top band.
- `_draw_strip`, `_draw_countdown`, `_draw_interlude` nhận `y_offset`.
- `_overlay_text` overlay text tại `strip_top - band_height`.
- `_fit_lyric_font_size` gọi theo từng chapter.
- Card dùng `picture_start`/`picture_end` (cộng cover).
- Nếu title/card chạm `_waveform_rect`, ẩn waveform trong `[picture_start, picture_end]`
  (MVP) hoặc dời waveform.
- `cue_at` / `interlude_ranges` nhận chapter boundaries.
- `render_picture` truyền tham số mới.
- `render_videos` nhận `transition_mode`/`transition_duration`; sau khi render
  picture gọi `apply_chapter_transitions`, rồi mux với audio đã transition.
- `_picture_identity` include card hash, style, chapter ranges, font sizes.
  Base picture/audio cache không phụ thuộc transition mode.

**`karaoke/pipeline.py`**

- `render_suite_job(...)` hoặc để trong `suite.py`; **không dùng `render_job`
  cho suite**.
- `export_gaps` cho suite: kiểm tra chapter project, lines, audio, image.
- `run_job` vẫn dành cho single song.
- `create_job`/`start_render` branch theo `kind`; suite dùng `render_suite_job`.
- Không gọi `save_timing_file` cho merged lines.

**`karaoke/access.py`**

- Thêm `grant_suite_paths(suite)`:
  - grant `output_dir`, `cover_image`;
  - với mỗi chapter: grant `project`, `image`;
  - load chapter project và gọi `grant_project_paths(chapter)` để grant audio,
    background, effects, outro;
  - grant thư mục `chapters/` và `.karaoke-media/`.
- Gọi helper này khi mở suite hoặc khi render suite.

**`karaoke/server.py`**

- Request models:
  - `SuiteFieldsRequest`
  - `SuiteChapterRequest`
  - `SuiteRenderRequest`
- Endpoints đề xuất:
  - `POST /api/suites` — tạo suite.
  - `POST /api/suites/open` — mở suite (hoặc dùng `/api/projects/open`).
  - `POST /api/suites/save` — lưu shared fields/chapters.
  - `POST /api/suites/chapters` — thêm chapter từ project path.
  - `POST /api/suites/chapters/reorder` — đổi thứ tự.
  - `POST /api/suites/chapters/remove`.
  - `POST /api/suites/chapters/{id}/relink`.
  - `POST /api/suites/{job_id}/render` — render.
  - `GET /api/jobs/{job_id}` — dùng lại.
- Khi mở/tạo suite: gọi `grant_suite_paths`.
- Khi thêm/bớt chapter: chỉ cập nhật danh sách suite; không mutate chapter project.
  `recent_projects` tự ẩn project được suite tham chiếu.
- Có thể gộp save/create để giảm endpoint.

**`karaoke/media.py`**

- Nếu muốn lưu metadata chương vào line khi debug:
  - thêm `chapter_id`, `chapter_start` vào `LINE_META_KEYS`.
- Không bắt buộc cho MVP vì compiler giữ metadata trong bộ nhớ.

### 8.2. Frontend

**`web/src/lib/types.ts`**

- `ProjectKind = "song" | "suite" | "chapter"`.
- `SuiteChapter`: `id`, `label`, `title`, `image`, `project`.
- `ChapterCardSettings`: canonical fields; không có `preset`/`hold`/`subtitle`.
- `Suite` extends các trường chung.
- `Project` thêm `kind?: ProjectKind`, `parent_suite?: string`,
  `chapters?: SuiteChapter[]`, `chapter_gap?: number`,
  `chapter_card?: ChapterCardSettings`.
- `recent` item thêm `kind`, `chapter_count`.
- `recent_projects` API mặc định không trả chapter; dashboard chỉ hiện suite/song.

**Trang mới `/suite`**

- `web/src/app/suite/page.tsx`
- `web/src/components/suite/suite-workspace.tsx`
- `web/src/components/suite/suite-setup.tsx`
- `web/src/components/suite/chapter-list.tsx`
- `web/src/components/suite/chapter-card-settings.tsx`
- `web/src/components/suite/suite-export.tsx`

UI bổ sung:

- Panel **Chuyển chương**:
  - `Mở sách` (`book`, mặc định), `Mờ dần` (`fade`), `Trượt ngang` (`slide`),
    `Cắt thẳng` (`cut`);
  - thời lượng `0.3–1.5s`, mặc định `0.7`.
- Trong **Tiêu đề chương**:
  - `Kiểu xuất hiện`: `Mờ dần`, `Chạy vào từ trái`, `Chạy vào từ phải`,
    `Trồi lên`, `Zoom`;
  - `Thời gian xuất hiện` (`fade_in`, mặc định `0.45s`).

Thành phần dùng lại:

- `image-tray` cho cover/chapter image.
- `presentation-settings` cho cover/outro.
- `overlay-effects` cho overlay toàn cục.
- `align-options` nếu sau này batch align.
- `jobs.ts` cho progress.
- `toast` cho thông báo.

**Dashboard**

- `web/src/components/dashboard.tsx`:
  - thêm card **Tạo tổ khúc**;
  - recent project có badge “Tổ khúc · 5 chương”;
  - route theo `kind`: suite → `/suite?project=...`, song → `/project?...`;
  - **không hiện chapter** (kind `chapter`, có `parent_suite`, hoặc được suite tham chiếu).

**Editor chương**

- Thêm nút **Quay lại tổ khúc** nếu project được mở từ suite.
- Có thể truyền query `?suite=...` hoặc đọc `suite_path` trong session.

### 8.3. Tests

- `tests/test_suite.py` (mới):
  - normalize schema;
  - shift lines;
  - timeline frame sums;
  - chapter card trigger formulas;
  - cache identity đổi khi title/duration đổi;
  - card `picture_start` = `cover_duration + song_start`;
  - gap: 3 chương, gap 2s → tổng +4s;
  - validation lỗi kèm label chương;
  - `font_size_by_chapter` khác nhau.
- `tests/test_background.py`:
  - timeline slots thay round-robin;
  - frame counts đúng;
  - legacy không có timeline vẫn chạy;
  - ảnh thiếu trong timeline báo lỗi, không bị drop.
- `tests/test_render.py`:
  - filter graph có card overlay sau text;
  - subtitle vẽ đúng chapter range;
  - `above_lyrics` không bị cắt (top band);
  - `bottom_left` không bị bar che tại `t_collapse`;
  - title + waveform cùng bật không chồng;
  - cover 5s: card chương 1 không hiện trước 5s.
- `tests/test_karaoke.py`:
  - project version 3;
  - legacy project load;
  - recent project kind; chapter bị ẩn;
  - suite save không rơi `kind`/`chapters`;
  - `grant_suite_paths` grant được media của chapter.
- Test tích hợp nhỏ:
  - 2 ảnh, 2 chương giả, audio ngắn 3s;
  - render không lỗi;
  - `ffprobe` đúng duration;
  - frame tại `t_collapse - 1/30`, `t_collapse`, `t_collapse + 1/30`
    khớp subtitle;
  - title entrance: frame đầu, giữa và cuối `fade_in` cho từng `enter_animation`;
  - transition synthetic 3 chương: default `book`, `fade`, `slide`, `cut`;
  - audio/video cùng ngắn `(N-1)*D` và không lệch sync;
  - fallback `cut` khi `xfade` lỗi.

---

## 9. UI/UX

### 9.1. Dashboard

Thêm:

```text
[ Tạo dự án mới ]  [ Tạo tổ khúc ]  [ Mở file dự án ]
```

Recent project card:

```text
Cổ Nguyệt Đường
Tổ khúc · 5 chương · 16:57
[ Mở tổ khúc ]
```

### 9.2. Màn tạo tổ khúc

Khối 1 — Thông tin chung:

- Tên tổ khúc.
- Tác giả.
- Ảnh cover.
- Thời lượng cover (mặc định 5s).
- Output profile.
- Thư mục xuất.
- Khoảng lặng giữa chương (mặc định 0).

Khối 2 — Tiêu đề chương:

- Preset UI (không lưu vào JSON):
  - `Subtitle` (title ở vùng subtitle → góc dưới trái).
  - `Center` (title giữa khung → góc dưới trái).
- Advanced:
  - Vị trí xuất hiện: vùng subtitle / giữa khung.
  - Vị trí dừng: góc dưới trái / trên dải lời.
  - Thu gọn khi: vào lời hoặc sau N giây / chỉ khi vào lời / chỉ sau N giây.
  - `collapse_after` (tổng từ lúc bắt đầu, đã gồm fade-in).
  - Cỡ title/subtitle; auto-fit/wrap.
  - Màu, shadow, stroke.
  - Format subtitle: `{label} · {title}`, `{label}`, `{title}`.
- Preview nhỏ (P2): hiển thị một khung giả lập title ở 3 mốc.

Khối 3 — Danh sách chương:

| # | Label | Tiêu đề | Ảnh nền | Project | Trạng thái | Hành động |
|---|---|---|---|---|---|---|
| 1 | Chương 1 | Hồ Tây... | ch01.png | 01....karaoke.json | Đã căn lời | Mở / Sửa / Xoá |
| 2 | Chương 2 | Mực đơm hoa | ch02.png | 02....karaoke.json | Chưa căn | Mở / Sửa |

- Kéo thả đổi thứ tự.
- Nút **Thêm chương** → chọn project `.karaoke.json` đã có.
- Nếu project thiếu: badge “Thiếu project” + nút **Relink**.
- Nút **Mở chương** → `/project?project=...` (tab mới hoặc cùng tab có nút quay lại).
- Nút **Xuất tổ khúc** chỉ bật khi tất cả chương:
  - có project;
  - có lines;
  - có original + instrumental;
  - có image sau fallback;
  - validation line/timing pass.
- Chapter project không hiện trên dashboard; chỉ hiện trong suite.

### 9.3. Khi mở chương

- Giữ nguyên toàn bộ editor hiện tại.
- Banner nhỏ: “Đang sửa chương 2 của tổ khúc Cổ Nguyệt Đường”.
- Nút **Quay lại tổ khúc**.
- Sau khi lưu/căn lời xong, quay lại suite; trạng thái chương tự cập nhật.

### 9.4. Xuất

- Bấm **Xuất tổ khúc**.
- Dùng job store hiện tại, nhưng chạy `render_suite_job` (không phải `render_job`).
- Log:
  - “Đang ghép audio 5 chương…”
  - “Đang dựng card chương 1/5…”
  - “Đang dựng background…”
  - “Đang ghép lời và tiếng…”
- Kết quả:
  - `Cổ Nguyệt Đường (có giọng) ....mp4`
  - `Cổ Nguyệt Đường (không lời) ....mp4`
- Nút mở thư mục xuất.

---

## 10. Test plan

### 10.1. Smoke test

Dùng `Mov 2 - Mực đơm hoa` (103.92s):

1. Tạo chapter project.
2. Nhập lời ngắn (có thể 1–2 câu) để test.
3. Tách stem hoặc dùng file giả.
4. Tạo suite 1 chương.
5. Xuất 16:9.
6. Kiểm tra:
   - cover chung 5s;
   - title chương xuất hiện sau cover;
   - title thu gọn đúng trigger;
   - subtitle ở đúng vị trí;
   - lời chạy đúng.

### 10.2. Test 5 chương

Mốc audio:

| Chương | Bắt đầu (s) | Kết thúc (s) | Frame bắt đầu | Frame kết thúc |
|---|---:|---:|---:|---:|
| 1 | 0,00 | 218,40 | 0 | 6552 |
| 2 | 218,40 | 322,32 | 6552 | 9670 |
| 3 | 322,32 | 544,68 | 9670 | 16340 |
| 4 | 544,68 | 802,28 | 16340 | 24068 |
| 5 | 802,28 | 1017,08 | 24068 | 30513 |

Frame tính bằng cumulative `round(start * fps)`; frame cuối của chương cuối được
gán bằng `song_frames = ceil(total * fps)` để tổng khớp tuyệt đối
(`ceil(1017.08 * 30) = 30513`).

Kiểm tra:

- `ffprobe` merged original = 1017.08s.
- `ffprobe` merged instrumental = 1017.08s.
- Video = 1022.08s (cộng cover 5s) ± 1 frame.
- Ảnh đổi đúng mốc.
- Title/subtitle chương đổi đúng mốc.
- **Card chương 1 không xuất hiện trước `picture_time=5.0s`**.
- **Subtitle/card tại `picture_time = 5.0 + 218.4 = 223.4s`** (chương 2), không
  phải 218.4s.
- Không có lời chương sau trước mốc.
- Không có countdown ở đầu chương.
- Không có interlude tự động ở ranh giới.
- Xuất lại lần 2 dùng cache.

Test gap:

- 3 chương giả, mỗi chương 10s, `chapter_gap=2`:
  - tổng audio = 34s;
  - `gap_after = [2, 2, 0]`;
  - card chương 2 bắt đầu ở `visual_start=10s`, audio chương 2 bắt đầu ở 12s;
  - background timeline tổng = 34s;
  - không có gap sau chương cuối.

### 10.3. Test cấu hình title

- `enter_position=subtitle`, `rest=bottom_left`, `trigger=lyrics`:
  - title lớn ở vùng subtitle;
  - thu gọn đúng lúc line đầu tiên bắt đầu;
  - subtitle ở góc dưới trái.
- `enter_position=center`, `rest=bottom_left`, `trigger=time(2.5)`:
  - title lớn giữa khung;
  - thu gọn sau 2.5s (tính từ `t0`, gồm fade-in).
- `rest=above_lyrics`:
  - subtitle dừng trên dải lời, trong top band;
  - không bị cắt bởi canvas strip;
  - không chạm waveform.
- `bottom_left`:
  - frame tại `picture_time = cover_duration + t_collapse - 1/30`, `... - 0`,
    `... + 1/30`;
  - subtitle không bị bar che, không “pop”.
- Title + waveform cùng bật:
  - card không chồng waveform; hoặc waveform ẩn trong lúc card.
- Chapter có line đầu tiên sát `t0`:
  - animation được nén, không lỗi.
- Chapter ngắn:
  - không tràn sang chương sau.
- Title/subtitle dài:
  - auto-fit/wrap, không tràn frame ở 16:9 và 9:16.
- Một chương có câu rất dài:
  - font size chương đó nhỏ hơn;
  - font size các chương khác không đổi.

### 10.4. Test lỗi

- Chapter project bị xoá → báo label chương + relink.
- Chapter thiếu instrumental → báo label chương.
- Chapter chưa căn lời → báo label chương.
- Chapter thiếu ảnh (cả override lẫn ảnh đầu project) → báo label chương.
- Line end vượt chapter length → báo line text + label chương.
- Hai chapter dùng cùng ảnh → vẫn đúng timeline, không báo lỗi.
- Chapter nằm ngoài allowed roots → `grant_suite_paths` phải grant trước.
- Output dir ngoài allowed roots → báo như app hiện tại.
- Tiêu đề suite trùng project khác → báo như `assert_project_path_available`.
- Project bị copy/move → báo relink, không tự sửa path.

Mỗi lỗi phải có thông báo rõ, không render nửa chừng.

---

## 11. Kế hoạch triển khai

### P0 — Spike (0,5–1 ngày)

Mục tiêu: chứng minh timeline + title card + ghép audio chạy được, chưa cần UI.

- Tạo 2 chapter project bằng app hiện tại.
- Viết `karaoke/suite.py` tối thiểu.
- Viết script `scripts/build_suite.py`:
  - nhận 2 project path;
  - ghép audio;
  - dịch lines;
  - timeline 2 ảnh;
  - render hard cut.
- Viết `chapter_cards.py` bản đơn giản:
  - title lớn → subtitle góc dưới trái;
  - chưa cần đủ trigger.
- Xuất và kiểm tra bằng mắt.

**Điều kiện qua P0:**

- Audio đúng tổng thời lượng.
- Ảnh đổi đúng mốc.
- Title/subtitle hiển thị đúng.
- Không lỗi ffmpeg.

### P1 — MVP (5–8 ngày)

- Schema suite + project version 3.
- `kind` song/suite/chapter; dashboard ẩn project được suite tham chiếu.
- Background timeline đầy đủ; validation ảnh/timing.
- Chapter card đầy đủ 2 preset + trigger.
- Subtitle persistent + top band cho `above_lyrics`.
- Đúng compositing order card trên text.
- Per-chapter lyric font size.
- Boundary guard + `song_time`/`picture_time`.
- `grant_suite_paths`.
- `render_suite_job` riêng, không dùng `render_job`.
- API + job render.
- Trang `/suite` + dashboard.
- Test 5 chương.

**Điều kiện qua P1:**

- Tạo/mở/sửa/xuất suite từ UI.
- Chương sửa bằng editor hiện tại.
- Xuất 2 video đúng.
- Legacy project vẫn mở được.
- Test suite pass, gồm cover offset, gap, top band, compositing, access.

### P1b — Smooth title + transition (2–3 ngày)

**Card mượt (0,5 ngày)**
- Title giữ nguyên khi collapse.
- Crossfade title → subtitle 0.15–0.20s cuối.
- Bump `CHAPTER_CARD_VERSION`.
- Test frame cuối khớp subtitle persistent.

**Title entrance (0,5 ngày)**
- `enter_animation`: `fade`, `slide_left`, `slide_right`, `rise`, `zoom`.
- Dùng `fade_in` làm thời lượng entrance, mặc định `0.45s`.
- UI chọn kiểu + thời gian xuất hiện.

**Chapter transition (1–2 ngày)**
- `karaoke/transitions.py`.
- `transition_mode`: `book` (mặc định), `fade`, `slide`, `cut`.
- `transition_duration`: mặc định `0.7s`.
- Cắt/nối picture bằng `xfade`, audio bằng `acrossfade`.
- Fallback `cut` khi lỗi.
- UI panel **Chuyển chương**.

### P2 — Hoàn thiện (2–4 ngày)

- `page_turn` thật thay cho xấp xỉ `horzopen`.
- `chapter_gap` + transition: test kỹ hoặc fallback.
- Cảnh báo va chạm subtitle/waveform.
- Preview title/transition trong màn tạo suite.
- Batch import thư mục.
- Portable suite: relative path hoặc bundle media.
- Dọn cache merged audio/card.
- Test portrait/square.
- Tài liệu vận hành.

---

## 12. Rủi ro và cách xử lý

| Rủi ro | Cách xử lý |
|---|---|
| Card hiện trong cover | Card dùng `picture_start = cover_duration + song_start`; test cover 5s |
| `above_lyrics` bị cắt | Mở top band cho text layer; overlay tại `strip_top - band_height` |
| Title đổi text bị giật | Giữ title khi collapse; crossfade cuối 0.15–0.20s |
| Card bị bar che / subtitle pop | Card overlay sau text; persistent subtitle vẽ sau bar; test 3 frame quanh `t_collapse` |
| Title/subtitle che lời | Vị trí `bottom_left` nằm dưới bar; nếu bar cao, giảm size hoặc đẩy xuống |
| Subtitle/title chạm waveform | Kiểm tra `_waveform_rect`; đẩy lên 8px hoặc ẩn waveform trong lúc card |
| Click ở điểm cắt audio | Fade 10–30ms mỗi đầu chương, không đổi timeline |
| Gap bị cộng dư | `gap_after[i]` chỉ cho `i < n-1`; test 3 chương gap 2s |
| Chapter stem lệch thời lượng | Lấy max, pad silence, log cảnh báo |
| Chapter project bị di chuyển | MVP dùng path tuyệt đối; UI báo thiếu và cho relink |
| Access chặn chapter | `grant_suite_paths` grant đệ quy project/image/audio/effects |
| Dashboard rác vì chapter | `recent_projects` ẩn project được suite tham chiếu; `kind="chapter"` là optional |
| Cache background cũ | Bump builder version; đưa timeline vào hash |
| Cache picture cũ | Đưa `card_hash`/style/chapter ranges/font sizes vào `_picture_identity` |
| Cache card theo path | Dùng content hash `card_hash`, không dùng path |
| Font lời nhỏ toàn tổ khúc | `font_size_by_chapter`; test câu dài ở một chương |
| Ảnh motion/asset dài hơn chương | Chia chunk theo `image_frames`, tái dùng segment cache |
| Transition làm lệch timing | P1b: picture/audio cùng ngắn `(N-1)*D`, test sync; fallback `cut` |
| File merged audio lớn | Cache có kiểm soát; có thể dùng FLAC; dọn theo tuổi |
| Chapter không có lời | Chặn xuất, báo rõ chương nào |
| Chapter không có instrumental | Chặn xuất, báo rõ chương nào |
| Chapter thiếu ảnh | `compile_suite` báo lỗi kèm label; không để background tự lọc |
| 5 chương cùng ảnh | Timeline vẫn đúng; segment cache dùng lại |

---

## 13. Việc cần làm ngay

1. Tạo 5 chapter project cho `Cổ Nguyệt Đường` bằng flow hiện tại.
2. Nhập lời cho từng chương.
3. Chạy tách stem + căn lời.
4. Làm P0 với 2 chương trước (`Mov 2` + một chương khác) để chốt giao diện title.
5. Làm P1b: smooth title → subtitle, title entrance, chuyển chương mặc định `book`.

---

## 14. Phụ lục — checklist acceptance

- [ ] Suite mở được từ dashboard.
- [ ] Suite có cover/title/artist chung.
- [ ] Mỗi chương có ảnh nền riêng.
- [ ] Title chương xuất hiện đúng lúc.
- [ ] Title thu gọn theo `lyrics`, `time`, hoặc `lyrics_or_time`.
- [ ] Subtitle dừng ở `bottom_left` hoặc `above_lyrics`.
- [ ] `above_lyrics` render trong top band, không bị cắt.
- [ ] Có option cả 2 preset khi tạo tổ khúc.
- [ ] Card không hiện trong cover; `picture_start` đúng.
- [ ] Audio ghép đúng tổng thời lượng, gap `(N-1)`.
- [ ] Ảnh đổi đúng mốc chương.
- [ ] Không có lời/countdown/interlude bleed ở ranh giới.
- [ ] Card nằm trên text; subtitle không bị bar che.
- [ ] Title → subtitle crossfade mượt, frame cuối khớp persistent subtitle.
- [ ] Title entrance: `fade` / `slide_left` / `slide_right` / `rise` / `zoom`.
- [ ] Chuyển chương: `book` mặc định, `fade`, `slide`, `cut`.
- [ ] Audio/video transition cùng thời lượng, không lệch sync.
- [ ] Title/subtitle không chạm waveform.
- [ ] Font size theo từng chương.
- [ ] Chapter project không hiện trên dashboard.
- [ ] `grant_suite_paths` hoạt động với chapter ngoài audio root.
- [ ] `render_suite_job` không ghi merged lines / không làm rơi schema.
- [ ] Xuất 2 video.
- [ ] Xuất lại dùng cache.
- [ ] Chapter sửa bằng editor hiện tại.
- [ ] Project cũ vẫn mở được.
- [ ] Test suite pass.

---

## 15. Trạng thái triển khai (2026-11-30)

Đã triển khai bản MVP:

- Schema `kind: "suite"` / `"chapter"`, `chapters`, `chapter_gap`, `chapter_card`.
- `karaoke/suite.py`: validate, ghép audio, dịch timing, background timeline,
  chapter cards, `render_suite_job`.
- `karaoke/chapter_cards.py`: title card alpha, subtitle góc dưới trái / trên dải lời,
  trigger `lyrics` / `time` / `lyrics_or_time`.
- `karaoke/background.py`: timeline theo chương, giữ segment cache.
- `karaoke/render.py`: card overlay sau text, subtitle top band, boundary guard,
  font size theo chương.
- `karaoke/access.py`: `grant_suite_paths` đệ quy.
- API: tạo/lưu/mở suite, chapter-info, render suite; job store dùng lại.
- UI `/suite`: cover chung, danh sách chương, title settings, xuất tổng.
- Dashboard/nav có Tổ khúc; chapter project bị ẩn khỏi recent.
- Test: `tests/test_suite.py`; toàn bộ suite test hiện có pass.

Đã kiểm chứng:

- Suite synthetic 2 chương: audio gap, đổi ảnh, title/subtitle, cover offset.
- Render rút gọn từ 3 dự án Bình Minh / Hà Nội: ảnh thật, hiệu ứng thật,
  title card, chuyển chương, hai output.
- UI build/typecheck và mở `/suite` trong browser.

Kế hoạch bổ sung đã chốt (2026-11-30, **chưa code**):

- Smooth title → subtitle bằng crossfade 0.15–0.20s cuối.
- Title entrance: `fade` mặc định, thêm `slide_left`, `slide_right`, `rise`, `zoom`.
- Chuyển chương: `book` mặc định (`horzopen`), thêm `fade`, `slide`, `cut`;
  duration mặc định `0.7s`; audio `acrossfade` cùng thời lượng.
- P2: `page_turn` thật, batch import, portable path, preview transition.
