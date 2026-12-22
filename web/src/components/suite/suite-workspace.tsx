"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";

import { PageHeader } from "@/components/ui/page-header";
import { Field, PathField, Select, TextInput } from "@/components/ui/field";
import {
  Badge,
  EmptyState,
  Panel,
  SectionTitle,
  btnGhost,
  btnPrimary,
  btnSecondary,
} from "@/components/ui/primitives";
import { IconExternal, IconFolder, IconPlus, IconRefresh, IconSave, IconTrash } from "@/components/ui/icons";
import { useNotices } from "@/components/ui/toast";
import { PROFILE_OPTIONS, fileName } from "@/lib/format";
import { readError } from "@/lib/api";
import { useDirty } from "@/lib/dirty";
import { trackJob } from "@/lib/jobs";
import {
  defaultPresentation,
  mergePresentation,
  type ChapterCardSettings,
  type CoverCreditOrder,
  type Presentation,
  type SuiteChapter,
} from "@/lib/types";

type Suite = {
  title: string;
  artist: string;
  cover_line: string;
  cover_image: string;
  output_profile: string;
  output_dir: string;
  cover_duration: number;
  image_duration: number;
  chapter_gap: number;
  /** Legacy global flag kept only for reading old payloads; the UI does not use it. */
  instrumental_only?: boolean;
  chapter_card: ChapterCardSettings;
  presentation: Presentation;
  chapters: SuiteChapter[];
  path: string;
  status: string;
  outputs?: { vocal?: string; instrumental?: string; single?: string; srt?: string; directory?: string } | null;
};

type ChapterInfo = SuiteChapter & {
  status?: string;
  line_count?: number;
  translated_count?: number;
  has_original?: boolean;
  has_instrumental?: boolean;
  cover_image?: string;
  background_images?: string[];
  path?: string;
  missing?: boolean;
};

type Job = {
  id: string;
  status: string;
  error: string;
  log: string[];
  render_percent?: number;
  outputs?: { vocal?: string; instrumental?: string; single?: string; srt?: string; directory?: string } | null;
};

function chapterHasLyrics(chapter: SuiteChapter): boolean {
  return chapter.has_lyrics ?? Boolean(chapter.project);
}

function AddChapterMenu({
  busy,
  disabled,
  highlightInstrumental = false,
  onAddLyrics,
  onAddInstrumental,
}: {
  busy: boolean;
  disabled: boolean;
  highlightInstrumental?: boolean;
  onAddLyrics: () => void;
  onAddInstrumental: () => void;
}) {
  const ref = useRef<HTMLDetailsElement>(null);
  const inactive = disabled || busy;
  const close = () => {
    if (ref.current) ref.current.open = false;
  };
  return (
    <details ref={ref} className="relative">
      <summary
        aria-disabled={inactive}
        onClick={(event) => {
          if (inactive) event.preventDefault();
        }}
        className={`${btnSecondary} list-none select-none ${inactive ? "pointer-events-none opacity-60" : "cursor-pointer"}`}
      >
        <IconPlus className="h-3.5 w-3.5" /> Thêm chương ▾
      </summary>
      <div className="absolute right-0 z-30 mt-1 w-60 rounded-xl border border-[var(--line)] bg-[var(--ink)] p-1 shadow-2xl">
        <button
          type="button"
          disabled={inactive}
          onClick={() => {
            close();
            onAddLyrics();
          }}
          className="block w-full rounded-lg px-3 py-2 text-left text-sm text-[var(--paper)] hover:bg-white/5 disabled:opacity-40"
        >
          Thêm chương có lời
          <span className="block text-[11px] leading-4 text-[var(--muted)]">Chọn project đã căn lời</span>
        </button>
        <button
          type="button"
          disabled={inactive}
          onClick={() => {
            close();
            onAddInstrumental();
          }}
          className={`block w-full rounded-lg px-3 py-2 text-left text-sm hover:bg-white/5 disabled:opacity-40 ${
            highlightInstrumental ? "text-[var(--gold)]" : "text-[var(--paper)]"
          }`}
        >
          Thêm chương không lời
          <span className="block text-[11px] leading-4 text-[var(--muted)]">
            Chọn audio + ảnh nền{highlightInstrumental ? " · gợi ý" : ""}
          </span>
        </button>
      </div>
    </details>
  );
}

const DEFAULT_CARD: ChapterCardSettings = {
  enter_position: "subtitle",
  rest_position: "bottom_left",
  collapse_trigger: "lyrics_or_time",
  collapse_after: 2.5,
  collapse_duration: 0.65,
  fade_in: 0.35,
  title_size: 120,
  subtitle_size: 34,
  subtitle_format: "{label} · {title}",
  title_color: "#fff4dc",
  subtitle_color: "#e8e0d2",
  shadow: true,
  stroke: 0,
};

function emptySuite(): Suite {
  return {
    title: "",
    artist: "",
    cover_line: "",
    cover_image: "",
    output_profile: "landscape_1080p",
    output_dir: "",
    cover_duration: 5,
    image_duration: 8,
    chapter_gap: 0,
    chapter_card: { ...DEFAULT_CARD },
    presentation: defaultPresentation(),
    chapters: [],
    path: "",
    status: "draft",
    outputs: null,
  };
}

function suiteFromProject(project: Partial<Suite>): Suite {
  return {
    ...emptySuite(),
    ...project,
    chapter_card: { ...DEFAULT_CARD, ...(project.chapter_card || {}) },
    presentation: mergePresentation(project.presentation),
    chapters: Array.isArray(project.chapters) ? project.chapters : [],
  };
}

export function SuiteWorkspace() {
  const params = useSearchParams();
  const router = useRouter();
  const { push } = useNotices();
  const projectPath = params.get("project") || "";
  const isNew = params.get("new") === "1";
  const instrumentalNew = params.get("instrumental") === "1";
  const [suite, setSuite] = useState<Suite>(() => emptySuite());
  const [loading, setLoading] = useState(Boolean(projectPath));
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [dirty, setDirty] = useState(false);

  async function hydrateChapters(chapters: SuiteChapter[]) {
    const hydrated = await Promise.all(
      chapters.map(async (chapter) => {
        const hasLyrics = chapterHasLyrics(chapter);
        if (!hasLyrics) {
          return {
            ...chapter,
            has_lyrics: false,
            missing: false,
            line_count: 0,
            has_original: true,
          };
        }
        if (!chapter.project) {
          return { ...chapter, has_lyrics: true, missing: true, line_count: 0 };
        }
        try {
          const response = await fetch("/api/suites/chapter-info", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: chapter.project }),
          });
          if (!response.ok) {
            if (response.status === 400 || response.status === 404) {
              return { ...chapter, has_lyrics: true, missing: true, line_count: 0 };
            }
            return chapter;
          }
          const info = (await response.json()) as ChapterInfo;
          return {
            ...chapter,
            has_lyrics: true,
            line_count: info.line_count,
            translated_count: info.translated_count ?? 0,
            status: info.status,
            has_original: info.has_original,
            has_instrumental: info.has_instrumental,
            missing: false,
            image: chapter.image || info.background_images?.[0] || info.cover_image || "",
          };
        } catch {
          return { ...chapter, has_lyrics: true, missing: true, line_count: 0 };
        }
      }),
    );
    const byId = new Map(hydrated.map((chapter) => [chapter.id, chapter as ChapterInfo]));
    const byProject = new Map(
      hydrated
        .filter((chapter) => chapterHasLyrics(chapter) && chapter.project)
        .map((chapter) => [chapter.project, chapter as ChapterInfo]),
    );
    setSuite((current) => ({
      ...current,
      chapters: current.chapters.map((chapter) => {
        const info = byId.get(chapter.id) || (chapterHasLyrics(chapter) ? byProject.get(chapter.project) : undefined);
        if (!info) return chapter;
        return {
          ...chapter,
          has_lyrics: chapterHasLyrics(chapter),
          line_count: info.line_count,
          translated_count: info.translated_count ?? 0,
          status: info.status,
          has_original: info.has_original,
          has_instrumental: info.has_instrumental,
          missing: info.missing,
          image: chapter.image || info.image,
        };
      }),
    }));
  }

  useEffect(() => {
    if (projectPath) {
      setLoading(true);
      fetch("/api/projects/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: projectPath }),
      })
        .then(async (response) => {
          if (!response.ok) throw new Error(await readError(response));
          const data = (await response.json()) as { project?: Record<string, unknown> };
          const project = data.project || {};
          if (project.kind !== "suite") throw new Error("File này không phải tổ khúc.");
          const loaded = suiteFromProject(project as Partial<Suite>);
          setSuite(loaded);
          setDirty(false);
          void hydrateChapters(loaded.chapters);
        })
        .catch((reason: unknown) => setError(String(reason)))
        .finally(() => setLoading(false));
      return;
    }
    setLoading(false);
    if (isNew) {
      setSuite(emptySuite());
      setDirty(false);
      fetch("/api/defaults")
        .then((response) => response.json())
        .then((data: { output_dir?: string }) => {
          if (data.output_dir) {
            setSuite((current) => (current.output_dir ? current : { ...current, output_dir: data.output_dir || "" }));
          }
        })
        .catch(() => undefined);
    }
  }, [projectPath, isNew, instrumentalNew]);

  useEffect(() => {
    if (!job || job.status === "done" || job.status === "error") return;
    const timer = window.setInterval(async () => {
      try {
        const response = await fetch(`/api/jobs/${job.id}`, { cache: "no-store" });
        if (!response.ok) return;
        const next = (await response.json()) as Job;
        setJob(next);
        if (next.status === "done") push({ tone: "success", message: "Đã xuất xong tổ khúc." });
        if (next.status === "error") push({ tone: "error", message: next.error || "Xuất tổ khúc thất bại." });
      } catch {
        /* keep polling */
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [job, push]);

  const totalChapters = suite.chapters.length;
  const instrumentalHint = instrumentalNew && totalChapters === 0;
  const readyChapters = suite.chapters.filter((chapter) => {
    if (chapterHasLyrics(chapter)) {
      return Boolean(chapter.project) && !(chapter as ChapterInfo).missing && Boolean(chapter.image);
    }
    return Boolean(chapter.audio && chapter.image);
  }).length;
  const output = useMemo(() => suite.outputs || job?.outputs || null, [suite.outputs, job?.outputs]);
  const rendering = job?.status === "rendering" || busy === "render";

  useDirty(
    "karaoke.suite",
    dirty,
    async () => Boolean(await save()),
    () => setDirty(false),
  );

  function update<K extends keyof Suite>(key: K, value: Suite[K]) {
    setSuite((current) => ({ ...current, [key]: value }));
    setDirty(true);
  }

  function updateCard<K extends keyof ChapterCardSettings>(key: K, value: ChapterCardSettings[K]) {
    setSuite((current) => ({
      ...current,
      chapter_card: { ...current.chapter_card, [key]: value },
    }));
    setDirty(true);
  }

  function updateCoverOrder(value: CoverCreditOrder) {
    setSuite((current) => ({
      ...current,
      presentation: {
        ...current.presentation,
        cover: { ...current.presentation.cover, credit_order: value },
      },
    }));
    setDirty(true);
  }

  function updateChapter(index: number, patch: Partial<ChapterInfo>) {
    setSuite((current) => ({
      ...current,
      chapters: current.chapters.map((chapter, itemIndex) =>
        itemIndex === index ? { ...chapter, ...patch } : chapter,
      ),
    }));
    setDirty(true);
  }

  async function browse(kind: string): Promise<string[]> {
    setBusy(kind);
    try {
      const response = await fetch("/api/browse", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind, initial_dir: "" }),
      });
      if (!response.ok) throw new Error(await readError(response));
      const data = (await response.json()) as { paths?: string[] };
      return data.paths || [];
    } catch (reason) {
      push({ tone: "error", message: String(reason) });
      return [];
    } finally {
      setBusy("");
    }
  }

  async function fetchChapterInfo(path: string): Promise<ChapterInfo> {
    const response = await fetch("/api/suites/chapter-info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    if (!response.ok) throw new Error(await readError(response));
    return (await response.json()) as ChapterInfo;
  }

  async function addChapter(hasLyrics: boolean) {
    if (hasLyrics) {
      const paths = await browse("project");
      const path = paths[0];
      if (!path) return;
      setBusy("chapter-info");
      try {
        const info = await fetchChapterInfo(path);
        const index = suite.chapters.length;
        const chapter: ChapterInfo = {
          ...info,
          id: `ch${String(index + 1).padStart(2, "0")}-${Date.now().toString(36)}`,
          label: `Chương ${index + 1}`,
          title: info.title || fileName(path).replace(".karaoke.json", ""),
          image: info.background_images?.[0] || info.cover_image || "",
          project: info.path || path,
          audio: "",
          has_lyrics: true,
          missing: false,
          line_count: info.line_count ?? 0,
          translated_count: info.translated_count ?? 0,
          has_original: info.has_original,
          has_instrumental: info.has_instrumental,
        };
        update("chapters", [...suite.chapters, chapter]);
      } catch (reason) {
        push({ tone: "error", message: String(reason) });
      } finally {
        setBusy("");
      }
      return;
    }
    const paths = await browse("audio");
    const path = paths[0];
    if (!path) return;
    const images = await browse("images");
    const index = suite.chapters.length;
    const chapter: ChapterInfo = {
      id: `ch${String(index + 1).padStart(2, "0")}-${Date.now().toString(36)}`,
      label: `Chương ${index + 1}`,
      title: fileName(path).replace(/\.[^.]+$/, ""),
      image: images[0] || "",
      project: "",
      audio: path,
      has_lyrics: false,
      missing: false,
      has_original: true,
      line_count: 0,
    };
    update("chapters", [...suite.chapters, chapter]);
    if (!chapter.image) {
      push({ tone: "info", message: "Chương chưa có ảnh nền — hãy chọn ảnh trước khi xuất." });
    }
  }

  async function toggleChapterLyrics(index: number, nextHasLyrics: boolean) {
    const chapter = suite.chapters[index];
    if (!chapter) return;
    if (chapterHasLyrics(chapter) === nextHasLyrics) return;
    if (nextHasLyrics) {
      let projectPath = chapter.project || "";
      if (!projectPath) {
        const paths = await browse("project");
        projectPath = paths[0] || "";
        if (!projectPath) return;
      }
      setBusy("chapter-info");
      try {
        const info = await fetchChapterInfo(projectPath);
        updateChapter(index, {
          has_lyrics: true,
          project: info.path || projectPath,
          title: chapter.title || info.title,
          image: chapter.image || info.background_images?.[0] || info.cover_image || "",
          line_count: info.line_count ?? 0,
          translated_count: info.translated_count ?? 0,
          status: info.status,
          has_original: info.has_original,
          has_instrumental: info.has_instrumental,
          missing: false,
        });
      } catch (reason) {
        push({ tone: "error", message: String(reason) });
      } finally {
        setBusy("");
      }
      return;
    }
    let audioPath = chapter.audio || "";
    if (!audioPath) {
      const paths = await browse("audio");
      audioPath = paths[0] || "";
      if (!audioPath) return;
    }
    updateChapter(index, {
      has_lyrics: false,
      audio: audioPath,
      missing: false,
      line_count: 0,
      has_original: true,
    });
  }

  async function relinkChapter(index: number) {
    const chapter = suite.chapters[index];
    if (!chapter) return;
    if (!chapterHasLyrics(chapter)) {
      const paths = await browse("audio");
      const path = paths[0];
      if (!path) return;
      updateChapter(index, {
        audio: path,
        has_lyrics: false,
        missing: false,
        has_original: true,
        line_count: 0,
      });
      return;
    }
    const paths = await browse("project");
    const path = paths[0];
    if (!path) return;
    setBusy("relink");
    try {
      const info = await fetchChapterInfo(path);
      updateChapter(index, {
        has_lyrics: true,
        project: info.path || path,
        title: chapter.title || info.title,
        image: info.background_images?.[0] || info.cover_image || chapter.image || "",
        line_count: info.line_count,
        translated_count: info.translated_count ?? 0,
        status: info.status,
        has_original: info.has_original,
        has_instrumental: info.has_instrumental,
        missing: false,
      });
    } catch (reason) {
      push({ tone: "error", message: String(reason) });
    } finally {
      setBusy("");
    }
  }

  async function refreshChapter(index: number) {
    const chapter = suite.chapters[index];
    if (!chapter || !chapterHasLyrics(chapter)) return;
    if (!chapter.project) {
      push({ tone: "error", message: "Chương này chưa có project để làm mới lời." });
      return;
    }
    setBusy(`refresh:${index}`);
    try {
      const info = await fetchChapterInfo(chapter.project);
      updateChapter(index, {
        has_lyrics: true,
        project: info.path || chapter.project,
        title: info.title || chapter.title,
        image: info.background_images?.[0] || info.cover_image || chapter.image || "",
        line_count: info.line_count ?? 0,
        translated_count: info.translated_count ?? 0,
        status: info.status,
        has_original: info.has_original,
        has_instrumental: info.has_instrumental,
        missing: false,
      });
      push({
        tone: "success",
        message: `Đã làm mới lời chương «${chapter.title || chapter.label}»: ${info.line_count ?? 0} câu, ${info.translated_count ?? 0} bản dịch tiếng Anh.`,
      });
    } catch (reason) {
      push({ tone: "error", message: String(reason) });
    } finally {
      setBusy("");
    }
  }

  function moveChapter(index: number, delta: number) {
    const next = [...suite.chapters];
    const target = index + delta;
    if (target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target], next[index]];
    update("chapters", next.map((chapter, itemIndex) => ({ ...chapter, label: chapter.label || `Chương ${itemIndex + 1}` })));
  }

  function removeChapter(index: number) {
    update("chapters", suite.chapters.filter((_chapter, itemIndex) => itemIndex !== index));
  }

  async function save(): Promise<Suite | null> {
    setBusy("save");
    setError("");
    try {
      const { instrumental_only: _legacyMode, ...suiteFields } = suite;
      const payload = {
        ...suiteFields,
        kind: "suite",
        project_path: suite.path,
        chapters: suite.chapters.map((chapter) => ({
          id: chapter.id,
          label: chapter.label,
          title: chapter.title,
          image: chapter.image,
          project: chapter.project || "",
          audio: chapter.audio || "",
          has_lyrics: chapterHasLyrics(chapter),
        })),
      };
      const response = await fetch(suite.path ? "/api/suites/save" : "/api/suites", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) throw new Error(await readError(response));
      const project = (await response.json()) as Partial<Suite>;
      const saved = suiteFromProject(project);
      setSuite(saved);
      setDirty(false);
      if (saved.path) {
        window.history.replaceState(null, "", `/suite?project=${encodeURIComponent(saved.path)}`);
      }
      void hydrateChapters(saved.chapters);
      push({ tone: "success", message: "Đã lưu tổ khúc." });
      return saved;
    } catch (reason) {
      const message = String(reason);
      setError(message);
      push({ tone: "error", message });
      return null;
    } finally {
      setBusy("");
    }
  }

  async function revealPath(path: string) {
    if (!path) return;
    setBusy("reveal");
    try {
      const response = await fetch("/api/reveal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path }),
      });
      if (!response.ok) throw new Error(await readError(response));
    } catch (reason) {
      push({ tone: "error", message: String(reason) });
    } finally {
      setBusy("");
    }
  }

  async function openOutputFolder() {
    const path = output?.single || output?.vocal || output?.instrumental || output?.directory || suite.output_dir;
    await revealPath(path || "");
  }

  async function renderSuite() {
    const saved = await save();
    if (!saved?.path) return;
    setBusy("render");
    setError("");
    try {
      const response = await fetch("/api/suites/render", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          project_path: saved.path,
          output_dir: saved.output_dir,
          format: "mp4",
        }),
      });
      if (!response.ok) throw new Error(await readError(response));
      const data = (await response.json()) as { id: string };
      const initial = { id: data.id, status: "rendering" as const, error: "", log: [], render_percent: 0, outputs: null, lines: null, duration: 0 };
      setJob(initial);
      trackJob(data.id, initial);
    } catch (reason) {
      const message = String(reason);
      setError(message);
      push({ tone: "error", message });
    } finally {
      setBusy("");
    }
  }

  if (loading) {
    return <p className="py-10 text-sm text-[var(--muted)]">Đang mở tổ khúc…</p>;
  }

  return (
    <>
      <PageHeader
        title={suite.title || "Tổ khúc mới"}
        description="Ghép chương có lời (project đã căn lời) và chương không lời (audio gốc + ảnh nền) theo thứ tự bất kỳ. Có ít nhất một chương có lời sẽ xuất 2 video (có giọng/không lời); tất cả không lời xuất 1 video."
        actions={
          <>
            <AddChapterMenu
              busy={busy !== ""}
              disabled={rendering}
              highlightInstrumental={instrumentalHint}
              onAddLyrics={() => void addChapter(true)}
              onAddInstrumental={() => void addChapter(false)}
            />
            <button type="button" className={btnSecondary} onClick={() => void save()} disabled={busy !== "" || rendering}>
              <IconSave /> {busy === "save" ? "Đang lưu…" : "Lưu"}
            </button>
            <button
              type="button"
              className={rendering ? btnSecondary : btnPrimary}
              onClick={() => void renderSuite()}
              disabled={busy !== "" || rendering || !totalChapters}
              aria-busy={rendering}
              title={rendering ? "Đang xuất" : undefined}
            >
              <IconRefresh className={rendering ? "h-4 w-4 animate-spin" : "h-4 w-4"} />
              {rendering ? "Đang xuất" : "Xuất tổ khúc"}
            </button>
          </>
        }
      />

      {error ? (
        <p className="mb-4 whitespace-pre-wrap rounded-xl border border-red-900/60 bg-red-950/30 px-3 py-2 text-xs leading-5 text-red-100">
          {error}
        </p>
      ) : null}

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="space-y-5">
          <Panel className="space-y-4">
            <SectionTitle>Thông tin chung</SectionTitle>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Tên tổ khúc" htmlFor="suite-title" className="sm:col-span-2">
                <TextInput
                  id="suite-title"
                  value={suite.title}
                  onChange={(event) => update("title", event.target.value)}
                  placeholder="Cổ Nguyệt Đường"
                />
              </Field>
              <Field label="Tác giả / Nghệ sĩ" htmlFor="suite-artist">
                <TextInput
                  id="suite-artist"
                  value={suite.artist}
                  onChange={(event) => update("artist", event.target.value)}
                  placeholder="Tác giả hoặc nghệ sĩ / dàn nhạc"
                />
              </Field>
              <Field label="Dòng chú thích trên bìa" htmlFor="suite-cover-line">
                <TextInput
                  id="suite-cover-line"
                  value={suite.cover_line}
                  onChange={(event) => update("cover_line", event.target.value)}
                  placeholder="Nhạc sĩ / nguồn gốc…"
                />
              </Field>
              <Field
                label="Thứ tự dòng trên bìa"
                htmlFor="suite-credit-order"
                hint="Mặc định: Tên tổ khúc → Chú thích → Tác giả."
              >
                <Select
                  id="suite-credit-order"
                  value={suite.presentation.cover.credit_order}
                  onChange={(event) => updateCoverOrder(event.target.value as CoverCreditOrder)}
                >
                  <option value="title_line_artist">Tên → Chú thích → Tác giả</option>
                  <option value="title_artist_line">Tên → Tác giả → Chú thích</option>
                </Select>
              </Field>
              <PathField
                label="Ảnh cover chung"
                value={suite.cover_image}
                placeholder="Chọn ảnh cover"
                busy={busy === "cover"}
                onBrowse={async () => {
                  const paths = await browse("cover");
                  if (paths[0]) update("cover_image", paths[0]);
                }}
              />
              <PathField
                label="Thư mục xuất"
                value={suite.output_dir}
                placeholder="Chọn thư mục xuất"
                busy={busy === "output"}
                onBrowse={async () => {
                  const paths = await browse("output");
                  if (paths[0]) update("output_dir", paths[0]);
                }}
              />
              <Field label="Định dạng video" htmlFor="suite-profile">
                <Select
                  id="suite-profile"
                  value={suite.output_profile}
                  onChange={(event) => update("output_profile", event.target.value)}
                >
                  {PROFILE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label} · {option.size}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Thời lượng cover (giây)" htmlFor="suite-cover-duration">
                <TextInput
                  id="suite-cover-duration"
                  type="number"
                  min={0}
                  step={0.5}
                  value={suite.cover_duration}
                  onChange={(event) => update("cover_duration", Number(event.target.value) || 0)}
                />
              </Field>
              <Field label="Khoảng lặng giữa chương (giây)" htmlFor="suite-gap">
                <TextInput
                  id="suite-gap"
                  type="number"
                  min={0}
                  max={30}
                  step={0.1}
                  value={suite.chapter_gap}
                  onChange={(event) => update("chapter_gap", Number(event.target.value) || 0)}
                />
              </Field>
            </div>
          </Panel>

          <Panel className="space-y-4">
            <SectionTitle>Tiêu đề chương</SectionTitle>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Vị trí xuất hiện">
                <Select
                  value={suite.chapter_card.enter_position}
                  onChange={(event) => updateCard("enter_position", event.target.value as ChapterCardSettings["enter_position"])}
                >
                  <option value="subtitle">Vùng subtitle (trên dải lời)</option>
                  <option value="center">Giữa khung</option>
                </Select>
              </Field>
              <Field label="Vị trí dừng">
                <Select
                  value={suite.chapter_card.rest_position}
                  onChange={(event) => updateCard("rest_position", event.target.value as ChapterCardSettings["rest_position"])}
                >
                  <option value="bottom_left">Góc dưới trái</option>
                  <option value="above_lyrics">Trên dải lời</option>
                </Select>
              </Field>
              <Field label="Thu gọn title">
                <Select
                  value={suite.chapter_card.collapse_trigger}
                  onChange={(event) =>
                    updateCard("collapse_trigger", event.target.value as ChapterCardSettings["collapse_trigger"])
                  }
                >
                  <option value="lyrics_or_time">Khi vào lời hoặc sau N giây</option>
                  <option value="lyrics">Chỉ khi vào lời</option>
                  <option value="time">Chỉ sau N giây</option>
                </Select>
              </Field>
              <Field label="Sau N giây" hint="Tính từ lúc chương bắt đầu, đã gồm fade-in.">
                <TextInput
                  type="number"
                  min={0}
                  max={120}
                  step={0.1}
                  value={suite.chapter_card.collapse_after}
                  onChange={(event) => updateCard("collapse_after", Number(event.target.value) || 0)}
                />
              </Field>
              <Field label="Cỡ title">
                <TextInput
                  type="number"
                  min={36}
                  max={240}
                  value={suite.chapter_card.title_size}
                  onChange={(event) => updateCard("title_size", Number(event.target.value) || 120)}
                />
              </Field>
              <Field label="Cỡ subtitle">
                <TextInput
                  type="number"
                  min={18}
                  max={80}
                  value={suite.chapter_card.subtitle_size}
                  onChange={(event) => updateCard("subtitle_size", Number(event.target.value) || 34)}
                />
              </Field>
              <Field label="Format subtitle" className="sm:col-span-2">
                <TextInput
                  value={suite.chapter_card.subtitle_format}
                  onChange={(event) => updateCard("subtitle_format", event.target.value)}
                />
              </Field>
            </div>
          </Panel>

          <Panel className="space-y-3">
            <SectionTitle
              action={
                <div className="flex items-center gap-2">
                  <Badge tone="info">{readyChapters}/{totalChapters} chương</Badge>
                  <AddChapterMenu
                    busy={busy !== ""}
                    disabled={rendering}
                    highlightInstrumental={instrumentalHint}
                    onAddLyrics={() => void addChapter(true)}
                    onAddInstrumental={() => void addChapter(false)}
                  />
                </div>
              }
            >
              Danh sách chương
            </SectionTitle>
            {totalChapters === 0 ? (
              <EmptyState
                title="Chưa có chương"
                description={
                  instrumentalHint
                    ? "Gợi ý: bấm Thêm chương không lời để chọn audio + ảnh nền cho chương đầu tiên. Sau đó bạn vẫn có thể thêm chương có lời và tick Có lời cho từng chương."
                    : "Thêm chương có lời từ project đã căn lời, hoặc chương không lời chỉ cần audio và ảnh nền. Mỗi chương có thể chọn loại riêng."
                }
              />
            ) : (
              <ol className="space-y-3">
                {suite.chapters.map((chapter, index) => {
                  const info = chapter as ChapterInfo;
                  const hasLyrics = chapterHasLyrics(chapter);
                  const audioReady = Boolean(chapter.audio);
                  const imageReady = Boolean(chapter.image);
                  let badgeTone: "danger" | "gold" | "success" | "muted" = "muted";
                  let badgeText = "";
                  if (hasLyrics) {
                    if (!chapter.project || info.missing) {
                      badgeTone = "danger";
                      badgeText = "Thiếu project";
                    } else if (!imageReady) {
                      badgeTone = "gold";
                      badgeText = "Có lời · Thiếu ảnh";
                    } else if (info.line_count) {
                      badgeTone = "success";
                      badgeText = `Có lời · ${info.line_count} câu`;
                    } else {
                      badgeTone = "muted";
                      badgeText = "Có lời · 0 câu";
                    }
                  } else if (!audioReady) {
                    badgeTone = "danger";
                    badgeText = "Thiếu audio";
                  } else if (!imageReady) {
                    badgeTone = "gold";
                    badgeText = "Thiếu ảnh";
                  } else {
                    badgeTone = "success";
                    badgeText = "Không lời";
                  }
                  return (
                    <li key={`${chapter.id}-${index}`} className="rounded-2xl border border-[var(--line)] bg-black/15 p-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="w-7 text-center text-xs text-[var(--muted)]">{index + 1}</span>
                        <TextInput
                          className="min-w-[160px] flex-1"
                          value={chapter.title}
                          onChange={(event) => updateChapter(index, { title: event.target.value })}
                          placeholder="Tên chương"
                        />
                        <TextInput
                          className="w-28"
                          value={chapter.label}
                          onChange={(event) => updateChapter(index, { label: event.target.value })}
                          placeholder="Chương 1"
                        />
                        <Badge tone={badgeTone}>{badgeText}</Badge>
                      </div>
                      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-[var(--muted)]">
                        <label
                          className="flex items-center gap-1.5 rounded-lg border border-[var(--line)] px-2 py-1 text-xs text-[var(--paper)]"
                          title="Tick: chương dùng project đã căn lời. Bỏ tick: chương dùng audio gốc (không lời)."
                        >
                          <input
                            type="checkbox"
                            className="accent-[var(--gold)]"
                            checked={hasLyrics}
                            disabled={busy !== "" || rendering}
                            onChange={(event) => void toggleChapterLyrics(index, event.target.checked)}
                          />
                          Có lời
                        </label>
                        <span className="truncate">
                          {hasLyrics
                            ? chapter.project
                              ? fileName(chapter.project)
                              : "Thiếu project"
                            : chapter.audio
                              ? fileName(chapter.audio)
                              : "Thiếu audio"}
                        </span>
                        {hasLyrics && typeof info.translated_count === "number" ? (
                          <span className="shrink-0 text-[var(--muted)]">
                            · {info.translated_count} bản dịch
                          </span>
                        ) : null}
                        <button
                          type="button"
                          className={btnGhost}
                          disabled={busy !== "" || rendering}
                          onClick={async () => {
                            const paths = await browse("images");
                            if (paths[0]) updateChapter(index, { image: paths[0] });
                          }}
                        >
                          <IconFolder className="h-3 w-3" /> {chapter.image ? fileName(chapter.image) : "Chọn ảnh"}
                        </button>
                        {hasLyrics ? (
                          <button
                            type="button"
                            className={btnGhost}
                            onClick={() => {
                              if (chapter.project) window.open(`/project?project=${encodeURIComponent(chapter.project)}`, "_blank");
                            }}
                            disabled={!chapter.project || info.missing}
                          >
                            <IconExternal className="h-3 w-3" /> Mở chương
                          </button>
                        ) : null}
                        {hasLyrics ? (
                          <button
                            type="button"
                            className={btnGhost}
                            title="Nạp lại lời, bản dịch, số câu, title, ảnh nền, trạng thái mới nhất từ project chương (ghi đè title/ảnh đang đặt trong tổ khúc). Không xoá cache ảnh."
                            onClick={() => void refreshChapter(index)}
                            disabled={busy !== "" || rendering || !chapter.project || info.missing}
                          >
                            <IconRefresh className="h-3 w-3" />{" "}
                            {busy === `refresh:${index}` ? "Đang làm mới…" : "Làm mới lời"}
                          </button>
                        ) : null}
                        <button
                          type="button"
                          className={btnGhost}
                          onClick={() => void relinkChapter(index)}
                          disabled={busy !== "" || rendering}
                        >
                          <IconFolder className="h-3 w-3" /> {hasLyrics ? "Đổi project" : "Đổi audio"}
                        </button>
                        <button type="button" className={btnGhost} onClick={() => moveChapter(index, -1)} disabled={index === 0}>
                          ↑
                        </button>
                        <button
                          type="button"
                          className={btnGhost}
                          onClick={() => moveChapter(index, 1)}
                          disabled={index === suite.chapters.length - 1}
                        >
                          ↓
                        </button>
                        <button type="button" className={btnGhost} onClick={() => removeChapter(index)}>
                          <IconTrash className="h-3 w-3" />
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ol>
            )}
          </Panel>
        </div>

        <aside className="space-y-4 lg:sticky lg:top-20">
          <Panel className="space-y-3">
            <SectionTitle>Xuất video</SectionTitle>
            {job ? (
              <div className="space-y-2 text-xs text-[var(--muted)]">
                <div className="flex items-center justify-between gap-2">
                  <Badge tone={job.status === "error" ? "danger" : job.status === "done" ? "success" : "gold"}>
                    {job.status}
                  </Badge>
                  <span>{job.render_percent ?? 0}%</span>
                </div>
                <div className="max-h-40 overflow-auto rounded-xl bg-black/30 p-2 font-mono text-[10px] leading-4">
                  {job.log.slice(-8).map((line, index) => (
                    <p key={`${index}-${line}`}>{line}</p>
                  ))}
                  {job.error ? <p className="text-red-300">{job.error}</p> : null}
                </div>
              </div>
            ) : (
              <p className="text-xs leading-5 text-[var(--muted)]">
                Lưu tổ khúc rồi bấm Xuất. Chương có lời cần project đã căn lời và đủ audio gốc/instrumental trong project;
                chương không lời cần audio và ảnh nền.
              </p>
            )}
            {output?.single || output?.vocal || output?.instrumental || output?.srt || output?.directory ? (
              <div className="space-y-2 text-xs">
                {output?.single ? (
                  <p className="truncate text-[var(--muted)]">Video: {fileName(output.single)}</p>
                ) : (
                  <>
                    {output?.vocal ? (
                      <p className="truncate text-[var(--muted)]">Có giọng: {fileName(output.vocal)}</p>
                    ) : null}
                    {output?.instrumental ? (
                      <p className="truncate text-[var(--muted)]">Không lời: {fileName(output.instrumental)}</p>
                    ) : null}
                  </>
                )}
                {output?.srt ? (
                  <p className="flex items-center gap-2 text-[var(--muted)]">
                    <span className="min-w-0 truncate">Phụ đề: {fileName(output.srt)}</span>
                    <button
                      type="button"
                      className="shrink-0 text-[var(--gold)] hover:text-white disabled:opacity-50"
                      onClick={() => void revealPath(output.srt || "")}
                      disabled={busy === "reveal"}
                    >
                      Hiện file
                    </button>
                  </p>
                ) : null}
                <button
                  type="button"
                  className={btnSecondary}
                  onClick={() => void openOutputFolder()}
                  disabled={busy === "reveal"}
                >
                  <IconFolder className="h-4 w-4" /> {busy === "reveal" ? "Đang mở…" : "Mở thư mục đã xuất"}
                </button>
              </div>
            ) : null}
          </Panel>

          <Panel className="space-y-2 text-xs leading-5 text-[var(--muted)]">
            <SectionTitle>Luồng làm việc</SectionTitle>
            <p>1. Thêm chương có lời (project đã căn lời) hoặc chương không lời (audio + ảnh nền).</p>
            <p>2. Chọn ảnh, title, subtitle cho từng chương; tick Có lời để đổi nguồn của chương.</p>
            <p>3. Lưu rồi xuất: có chương có lời sẽ ra 2 video (có giọng/không lời); tất cả không lời ra 1 video.</p>
            <p className="text-[var(--paper)]">Sửa lời và phụ đề tiếng Anh vẫn mở từng chương bằng editor hiện tại.</p>
          </Panel>
        </aside>
      </div>
    </>
  );
}
