"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { AlignOptions } from "@/components/align-options";
import { AudioRestore } from "@/components/audio-restore";
import { HomeGate } from "@/components/home-gate";
import { PhaseStepper } from "@/components/phase-stepper";
import { ProjectSetup } from "@/components/project-setup";
import { TimingEditor, type ExportOptions } from "@/components/timing-editor";
import { PageHeader } from "@/components/ui/page-header";
import { Badge, btnGhost, btnSecondary } from "@/components/ui/primitives";
import { useNotices } from "@/components/ui/toast";
import type { TimedLine } from "@/lib/cue";
import { clearSession, sessionKeys, useSessionState } from "@/lib/session";
import { trackJob, useTrackedJob } from "@/lib/jobs";
import { useSettings } from "@/lib/settings";
import { useGuardedNavigate } from "@/lib/navigation";
import {
  emptyFields,
  fieldsFromProject,
  fieldsPayload,
  mergePresentation,
  mergeTypography,
  mergeWaveform,
  sungCount,
  type Job,
  type Phase,
  type Project,
  type ProjectFields,
  type RestoreSettings,
} from "@/lib/types";

function projectIsExported(project: Project | null | undefined): boolean {
  return project?.status === "exported" || Boolean(project?.outputs);
}

type BrowseKind = "original" | "vocal" | "instrumental" | "cover" | "images" | "output" | "project" | "outro";

function replaceProjectUrl(
  router: ReturnType<typeof useRouter>,
  path: string,
  jobId: string,
  expectedPath: string,
) {
  if (typeof window === "undefined" || window.location.pathname !== "/project") return;
  const current = new URLSearchParams(window.location.search).get("project") || "";
  if (!current) return;
  if (expectedPath && !samePath(current, expectedPath)) return;
  const query = new URLSearchParams({ project: path });
  if (jobId) query.set("job", jobId);
  router.replace(`/project?${query.toString()}`);
}

function samePath(left: string, right: string) {
  if (!left || !right) return false;
  try {
    return left.normalize("NFC") === right.normalize("NFC");
  } catch {
    return left === right;
  }
}

async function readError(response: Response) {
  try {
    const body = await response.json();
    return body.detail || "Yêu cầu không thành công.";
  } catch {
    return "Yêu cầu không thành công.";
  }
}

export function MakerForm() {
  const router = useRouter();
  const params = useSearchParams();
  const projectParam = params.get("project") || "";
  const jobParam = params.get("job") || "";
  const viewParam = params.get("view") || "";
  const startNew = params.get("new") === "1";
  const { settings } = useSettings();
  const { push } = useNotices();
  const guardedNavigate = useGuardedNavigate();
  const handledParam = useRef("");
  const restoredJob = useRef("");
  const recoveredJob = useRef("");
  const [openedProject, setOpenedProject] = useState("");
  const [restoringJob, setRestoringJob] = useState(false);

  const [phase, setPhase] = useSessionState<Phase>(sessionKeys.makerPhase, "home");
  const [fields, setFields] = useSessionState<ProjectFields>(sessionKeys.makerFields, () => emptyFields());
  const [hasLines, setHasLines] = useSessionState<boolean>(sessionKeys.makerHasLines, false);
  const [alignReturn, setAlignReturn] = useSessionState<Phase>(sessionKeys.makerAlignReturn, "setup");
  const [jobId, setJobId] = useSessionState<string>(sessionKeys.makerJob, "");
  const [notice, setNotice] = useState("");
  const [busyBrowse, setBusyBrowse] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [alignNow, setAlignNow] = useState(0);
  const [exportRequest, setExportRequest] = useState<number | null>(null);
  const [projectExported, setProjectExported] = useState(false);
  const clearExportRequest = useCallback(() => setExportRequest(null), []);
  // Track the saved job id unconditionally: gating it on the URL/project path
  // froze the align log whenever the two spellings differed. The effect below
  // still refuses to copy another project's job into this one.
  const tracked = useTrackedJob(jobId || null);

  const aligning = job?.status === "running";
  const rendering = job?.status === "rendering";
  const exported = job?.status === "done" || Boolean(job?.outputs) || projectExported;
  const canReExport =
    exported && hasLines && !aligning && !rendering && (phase === "edit" || phase === "setup");
  const displayPhase: Phase = phase === "edit" ? "edit" : phase;
  const alignStart = job?.started ?? job?.created;
  const alignElapsed = alignStart && alignNow ? Math.max(0, Math.floor((alignNow - alignStart * 1000) / 1000)) : 0;
  const alignClock = `${Math.floor(alignElapsed / 60)}:${String(alignElapsed % 60).padStart(2, "0")}`;
  const alignStep = job?.log?.length ? job.log[job.log.length - 1] : "Đang chuẩn bị…";

  useEffect(() => {
    if (!tracked) return;
    if (job?.id) {
      // Already showing this exact job: always accept its updates. Comparing
      // paths here could freeze the log again on a spelling mismatch.
      if (tracked.id !== job.id) return;
    } else if (
      tracked.project_path &&
      fields.project_path &&
      !samePath(tracked.project_path, fields.project_path)
    ) {
      return;
    }
    setJob(tracked);
  }, [tracked, job?.id, fields.project_path]);

  useEffect(() => {
    if (phase !== "align" || job?.status !== "running") return;
    const tick = () => setAlignNow(Date.now());
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [phase, job?.status, job?.id]);

  useEffect(() => {
    if (!job?.id) return;
    setJobId(job.id);
    trackJob(job.id, job);
  }, [job?.id, job?.status, job?.background?.state]);

  useEffect(() => {
    if (!tracked) return;
    if (tracked.status !== "error" || !tracked.error.includes("Không thấy tác vụ")) return;
    if (job?.id && tracked.id !== job.id) return;
    if (recoveredJob.current === tracked.id) return;
    recoveredJob.current = tracked.id;
    setJob(null);
    setJobId("");
    clearSession(sessionKeys.makerJob);
    if (!projectParam) {
      if (phase === "edit" || phase === "align" || phase === "restore") {
        setPhase("setup");
        push({
          tone: "error",
          message: "Phiên làm việc trước đã hết (server có thể đã restart). Hãy mở lại dự án đã lưu.",
        });
      }
      return;
    }
    // The server restarted (or pruned the job) while a project is open. Reopen
    // it from the saved file instead of leaving a dead editor/align screen.
    handledParam.current = `p:${projectParam}`;
    void (async () => {
      const opened = await openProjectPath(projectParam);
      if (opened) {
        push({
          tone: "info",
          message: "Server đã khởi động lại. Đã mở lại dự án từ file đã lưu.",
        });
      }
    })();
  }, [tracked?.id, tracked?.status, job?.id, projectParam, phase, push]);

  useEffect(() => {
    if (!tracked) return;
    if (job?.id && tracked.id !== job.id) return;
    if (
      tracked.project_path &&
      fields.project_path &&
      !samePath(tracked.project_path, fields.project_path)
    ) {
      return;
    }
    if (tracked.status === "editing" || tracked.status === "done") {
      setPhase("edit");
      setHasLines(Boolean(tracked.lines?.length));
      if (tracked.project) setFields(fieldsFromProject(tracked.project));
    }
  }, [tracked?.id, tracked?.status, job?.id, fields.project_path]);

  useEffect(() => {
    fetch("/api/defaults")
      .then((response) => response.json())
      .then((data) => {
        if (data.output_dir) {
          setFields((current) => (current.output_dir ? current : { ...current, output_dir: data.output_dir }));
        }
      })
      .catch(() => {
        push({ tone: "error", message: "Chưa kết nối được phần xử lý. Hãy chạy server Python rồi tải lại trang." });
      });
  }, []);

  useEffect(() => {
    if (jobParam) return;
    if (projectParam) {
      const key = `p:${projectParam}`;
      if (handledParam.current === key) return;
      handledParam.current = key;
      setOpenedProject("");
      setJob(null);
      setJobId("");
      clearSession(sessionKeys.makerJob);
      void openProjectPath(projectParam, viewParam === "setup");
      return;
    }
    if (startNew && handledParam.current !== "new") {
      handledParam.current = "new";
      setOpenedProject("");
      startCreate();
    }
  }, [projectParam, startNew, jobParam, viewParam]);

  useEffect(() => {
    if (!jobParam || jobParam === job?.id) return;
    if (restoredJob.current === jobParam) return;
    restoredJob.current = jobParam;
    setRestoringJob(true);
    let cancelled = false;
    void (async () => {
      try {
        const response = await fetch(`/api/jobs/${jobParam}`, { cache: "no-store" });
        if (!response.ok) throw new Error("job");
        const data = (await response.json()) as Job;
        if (cancelled) return;
        setJob(data);
        setJobId(data.id);
        trackJob(data.id, data);
        setHasLines(Boolean(data.lines?.length));
        if (data.project) {
          setFields(fieldsFromProject(data.project));
          setProjectExported(projectIsExported(data.project));
        }
        let nextPhase: Phase = data.lines?.length ? "edit" : "setup";
        if (data.status === "running") nextPhase = "align";
        else if (["separating", "ready", "needs_split"].includes(data.status)) {
          nextPhase = "restore";
        }
        if (viewParam === "align" || viewParam === "restore" || viewParam === "setup") {
          nextPhase = viewParam;
        }
        setPhase(nextPhase);
        const path = data.project_path || data.project?.path || projectParam;
        if (path) {
          setOpenedProject(path);
          handledParam.current = `p:${path}`;
        }
      } catch {
        if (cancelled) return;
        // Keep the attempted param in the ref: the fallback opens a new job,
        // which changes job?.id, and we must not retry the dead job in a loop.
        setJob(null);
        setJobId("");
        if (projectParam) {
          handledParam.current = "";
          setOpenedProject("");
          void openProjectPath(projectParam);
        } else {
          setPhase("home");
        }
      } finally {
        if (!cancelled) setRestoringJob(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [jobParam, projectParam]);

  useEffect(() => {
    if (!jobParam) restoredJob.current = "";
  }, [jobParam]);

  useEffect(() => {
    if (startNew) return;
    if (projectParam && !samePath(openedProject, projectParam)) return;
    if (phase === "home" || !fields.project_path) return;
    const query = new URLSearchParams({ project: fields.project_path });
    if (phase === "setup") {
      query.set("view", "setup");
    } else if (phase === "align" || phase === "restore") {
      if (job?.id) {
        query.set("job", job.id);
        query.set("view", phase);
      }
    } else if (job?.id && phase === "edit") {
      query.set("job", job.id);
    }
    const target = `/project?${query.toString()}`;
    const current = `${window.location.pathname}${window.location.search}`;
    if (current !== target) router.replace(target);
  }, [fields.project_path, phase, projectParam, openedProject, startNew, job?.id, router]);

  async function browse(kind: BrowseKind) {
    setNotice("");
    setBusyBrowse(kind);
    try {
      const response = await fetch("/api/browse", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind, initial_dir: kind === "project" ? fields.output_dir : "" }),
      });
      if (!response.ok) {
        setNotice(await readError(response));
        return [];
      }
      const data = await response.json();
      return (data.paths || []) as string[];
    } catch {
      setNotice("Không mở được hộp thoại chọn file. Kiểm tra server Python đang chạy.");
      return [];
    } finally {
      setBusyBrowse("");
    }
  }

  async function browseSetup(kind: Exclude<BrowseKind, "project">) {
    const paths = await browse(kind);
    if (paths.length === 0) return;
    if (kind === "images") {
      setFields((current) => ({
        ...current,
        background_images: [...current.background_images, ...paths.filter((path) => !current.background_images.includes(path))],
      }));
      return;
    }
    const selected = paths[0];
    if (kind === "cover") {
      setFields((current) => ({ ...current, cover_image: selected }));
      return;
    }
    if (kind === "outro") {
      setFields((current) => {
        const presentation = mergePresentation(current.presentation);
        return {
          ...current,
          presentation: { ...presentation, outro: { ...presentation.outro, image: selected } },
        };
      });
      return;
    }
    if (kind === "output") {
      setFields((current) => ({ ...current, output_dir: selected }));
      return;
    }

    let matched = { vocal: "", instrumental: "", original: "", title: "" };
    try {
      const response = await fetch("/api/match", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: selected }),
      });
      if (response.ok) matched = await response.json();
    } catch {
      /* keep manual selection */
    }
    setFields((current) => ({
      ...current,
      original_audio: kind === "original" ? selected : current.original_audio || matched.original || "",
      vocal_audio: kind === "vocal" ? selected : current.vocal_audio || matched.vocal || "",
      instrumental_audio: kind === "instrumental" ? selected : current.instrumental_audio || matched.instrumental || "",
      title: current.title || matched.title || "",
    }));
  }

  async function reveal(path: string) {
    await fetch("/api/reveal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
  }

  function projectDefaults() {
    return {
      ...emptyFields(settings.output_dir),
      device: settings.device || "cpu",
      model_name: settings.model_name || "small",
      align_strategy:
        settings.align_strategy === "gemini_lines"
          ? ("gemini_lines" as const)
          : ("whisper" as const),
      gemini_model: settings.gemini_model || "gemini-3.8-flash",
      google_audio_consent: Boolean(settings.google_audio_consent),
      whisper_engine: settings.whisper_engine || "auto",
      whisper_vad: settings.whisper_vad || "off",
      gemini_chunk_workers: String(settings.gemini_chunk_workers ?? 3),
      align_parallel: settings.align_parallel !== false,
    };
  }

  function startCreate() {
    setNotice("");
    setJob(null);
    setProjectExported(false);
    setHasLines(false);
    setFields(projectDefaults());
    setAlignReturn("setup");
    setPhase("setup");
    setOpenedProject("");
    setJobId("");
    clearSession(sessionKeys.makerJob);
    router.replace("/project");
  }

  async function openProject() {
    setNotice("");
    const paths = await browse("project");
    const path = paths[0];
    if (!path) return;
    await guardedNavigate(`/project?project=${encodeURIComponent(path)}`);
  }

  async function openProjectPath(path: string, keepSetup = false): Promise<boolean> {
    setNotice("");
    try {
      const response = await fetch("/api/projects/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path }),
      });
      if (!response.ok) {
        setNotice(await readError(response));
        handledParam.current = "";
        setOpenedProject("");
        setJob(null);
        setProjectExported(false);
        setJobId("");
        setHasLines(false);
        setFields(projectDefaults());
        setPhase("home");
        return false;
      }      const data = (await response.json()) as {
        phase: "setup" | "edit";
        project: Project;
        job: Job | null;
        notice?: string;
      };
      if (data.project.kind === "suite") {
        handledParam.current = `p:${path}`;
        router.replace(`/suite?project=${encodeURIComponent(path)}`);
        return true;
      }
      setFields(fieldsFromProject(data.project));
      setHasLines(Boolean(data.project.lines?.length));
      setProjectExported(projectIsExported(data.project));
      if (data.notice) push({ tone: "info", message: data.notice });
      setOpenedProject(path);
      // An explicit ?view=setup (refresh/bookmark) stays in setup; opening a
      // project from the dashboard has no view and goes to its natural phase.
      if (keepSetup) {
        setJob(null);
        setJobId("");
        setPhase("setup");
      } else if (data.phase === "edit" && data.job) {
        setJob(data.job);
        setJobId(data.job.id);
        setPhase("edit");
      } else {
        setJob(null);
        setJobId("");
        setPhase("setup");
      }
      handledParam.current = `p:${path}`;
      return true;
    } catch {
      setNotice("Không mở được dự án. Server Python chưa chạy bản mới.");
      handledParam.current = "";
      setOpenedProject("");
      setJob(null);
      setProjectExported(false);
      setJobId("");
      setHasLines(false);
      setFields(projectDefaults());
      setPhase("home");
      return false;
    }
  }

  function setupReady(requireStems: boolean) {
    if (!fields.title.trim() || !fields.artist.trim()) {
      setNotice("Nhập tên bài hát và tác giả.");
      return false;
    }
    if (!fields.original_audio || (requireStems && (!fields.vocal_audio || !fields.instrumental_audio))) {
      setNotice(requireStems ? "Chọn đủ audio gốc, vocal và instrumental." : "Chọn audio gốc.");
      return false;
    }
    if (sungCount(fields.lyrics) === 0) {
      setNotice("Nhập lời hát. Dòng nằm trọn trong [ngoặc] sẽ được bỏ.");
      return false;
    }
    if (!fields.cover_image && fields.background_images.length === 0) {
      setNotice("Chọn ảnh bìa hoặc ít nhất một ảnh nền.");
      return false;
    }
    if (!fields.output_dir) {
      setNotice("Chọn thư mục xuất.");
      return false;
    }
    return true;
  }

  async function continueRestore(event?: FormEvent) {
    event?.preventDefault();
    setNotice("");
    if (!setupReady(false)) return;
    try {
      const response = await fetch("/api/restore/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(fieldsPayload(fields)),
      });
      if (!response.ok) {
        setNotice(await readError(response));
        return;
      }
      const data = (await response.json()) as { project: Project; job: Job };
      setFields(fieldsFromProject(data.project));
      setJob(data.job);
      setPhase("restore");
    } catch {
      setNotice("Không mở được bước tách và trộn. Server Python chưa chạy.");
    }
  }

  function openAlign(back: Phase) {
    setNotice("");
    if (back !== "edit" && !setupReady(true)) return;
    setAlignReturn(back);
    setPhase("align");
  }

  // Setup primary action: when the project already has both stems, skip the
  // separate restore phase and go straight to aligning the lyrics.
  function submitSetup(event: FormEvent) {
    event.preventDefault();
    if (hasLines) {
      void resumeEdit();
      return;
    }
    if (fields.vocal_audio && fields.instrumental_audio) {
      openAlign("setup");
      return;
    }
    void continueRestore(event);
  }

  async function startAlign() {
    setNotice("");
    const threshold = fields.no_speech_threshold.trim();
    if (threshold !== "" && (Number.isNaN(Number(threshold)) || Number(threshold) < 0 || Number(threshold) > 1)) {
      setNotice("Ngưỡng không-lời phải từ 0 đến 1, hoặc để trống.");
      return;
    }
    const payload = fieldsPayload(fields);
    try {
      if (alignReturn === "edit" && job) {
        const response = await fetch(`/api/jobs/${job.id}/realign`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            model_name: payload.model_name,
            device: payload.device,
            no_speech_threshold: payload.no_speech_threshold,
            whisper_retry: payload.whisper_retry,
            align_strategy: payload.align_strategy,
            gemini_model: payload.gemini_model,
            google_audio_consent: payload.google_audio_consent,
            whisper_engine: payload.whisper_engine,
            whisper_vad: payload.whisper_vad,
            gemini_chunk_workers: payload.gemini_chunk_workers,
            align_parallel: payload.align_parallel,
          }),
        });
        if (!response.ok) {
          setNotice(await readError(response));
          return;
        }
        setJob((current) =>
          current
            ? {
                ...current,
                status: "running",
                started: Date.now() / 1000,
                error: "",
                log: [...current.log, `Đã gửi lệnh ghép chữ lại bằng ${payload.model_name}.`],
              }
            : current,
        );
        return;
      }
      const response = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) {
        setNotice(await readError(response));
        return;
      }
      const data = await response.json();
      const startedAt = Date.now() / 1000;
      setJob({
        id: data.id,
        status: "running",
        created: startedAt,
        started: startedAt,
        log: [`Đã gửi việc căn lời bằng ${payload.model_name}.`],
        error: "",
        outputs: null,
        lines: null,
        duration: 0,
      });
    } catch {
      setNotice("Không gửi được việc. Server Python chưa chạy.");
    }
  }

  async function resumeEdit(): Promise<boolean> {
    setNotice("");
    if (!fields.project_path) {
      setNotice("Chưa có file dự án để cập nhật.");
      return false;
    }
    if (!fields.vocal_audio) {
      setNotice("Cần file vocal để nghe và biên tập.");
      return false;
    }
    try {
      const response = await fetch("/api/projects/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(fieldsPayload(fields)),
      });
      if (!response.ok) {
        setNotice(await readError(response));
        return false;
      }
      const data = (await response.json()) as { phase: string; project: Project; job: Job | null };
      setFields(fieldsFromProject(data.project));
      setHasLines(Boolean(data.project.lines?.length));
      setProjectExported(projectIsExported(data.project));
      const path = data.project.path || fields.project_path;
      if (path) {
        setOpenedProject(path);
        handledParam.current = `p:${path}`;
        replaceProjectUrl(router, path, data.job?.id || "", fields.project_path);
      }
      if (data.job) {
        setJob(data.job);
        setPhase("edit");
        return true;
      }
      setNotice("Chưa vào được biên tập. Kiểm tra lại vocal và timing trong dự án.");
      return false;
    } catch {
      setNotice("Không cập nhật được dự án. Server Python chưa chạy.");
      return false;
    }
  }

  async function requestExportAgain() {
    if (!canReExport) return;
    if (!job) {
      const ok = await resumeEdit();
      if (!ok) {
        setExportRequest(null);
        return;
      }
    }
    setExportRequest(Date.now());
    setPhase("edit");
  }

  function resumeEditing() {
    setJob((current) => {
      if (!current || (current.status !== "done" && current.status !== "error")) return current;
      return { ...current, status: "editing", error: "" };
    });
  }

  async function browseExportDir() {
    const paths = await browse("output");
    const selected = paths[0] || null;
    if (selected) {
      setFields((current) => ({ ...current, output_dir: selected }));
    }
    return selected;
  }

  async function buildBackground(rebuild: boolean) {
    if (!job) return;
    setNotice("");
    try {
      const response = await fetch(`/api/jobs/${job.id}/background`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rebuild }),
      });
      if (!response.ok) {
        setNotice(await readError(response));
        return;
      }
      setJob((current) =>
        current ? { ...current, background: { state: "building", percent: 0 } } : current,
      );
    } catch {
      setNotice("Không gửi được lệnh dựng nền. Kiểm tra server Python đang chạy.");
    }
  }

  async function cleanupBackground() {
    if (!job) return;
    try {
      const response = await fetch(`/api/jobs/${job.id}/background/cleanup`, { method: "POST" });
      if (!response.ok) {
        setNotice(await readError(response));
        return;
      }
      const data = (await response.json()) as { deleted?: string[] };
      push({
        tone: "success",
        message: data.deleted?.length
          ? `Đã dọn ${data.deleted.length} bản nền cũ.`
          : "Không có bản nền cũ nào đủ điều kiện để dọn.",
      });
    } catch {
      setNotice("Không dọn được bản nền cũ. Kiểm tra server Python đang chạy.");
    }
  }

  async function renderVideos(nextLines: TimedLine[], options: ExportOptions) {
    if (!job) return;
    setNotice("");
    try {
      const response = await fetch(`/api/jobs/${job.id}/render`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lines: nextLines,
          output_dir: options.output_dir,
          format: options.format,
          waveform: mergeWaveform(options.waveform ?? fields.waveform),
          presentation: mergePresentation(fields.presentation),
          typography: mergeTypography(fields.typography),
        }),
      });
      if (!response.ok) {
        setNotice(await readError(response));
        return;
      }
      setFields((current) => ({ ...current, output_dir: options.output_dir || current.output_dir }));
      setJob((current) => (current ? { ...current, status: "rendering", error: "" } : current));
    } catch {
      setNotice("Không gửi được lệnh xuất video. Server Python chưa chạy.");
    }
  }

  return (
    <div>
      <PageHeader
        title={fields.title || "Dự án Karaoke"}
        description={
          fields.artist
            ? `${fields.artist}${fields.project_path ? " · dự án đã lưu" : " · chưa lưu"}`
            : "Khai báo audio, lời và ảnh; căn lời rồi xuất hai video."
        }
        actions={
          <>
            {canReExport ? (
              <button
                type="button"
                className={btnSecondary}
                onClick={() => {
                  void requestExportAgain();
                }}
              >
                Xuất lại
              </button>
            ) : null}
            <Badge tone={exported ? "success" : hasLines ? "info" : "muted"}>
              {exported ? "Đã xuất" : hasLines ? "Đã ghép lời" : "Nháp"}
            </Badge>
            <button type="button" className={btnGhost} onClick={() => void guardedNavigate("/")}>
              Danh sách dự án
            </button>
          </>
        }
      >
        <PhaseStepper phase={displayPhase} rendering={rendering} exported={exported} />
      </PageHeader>

      {restoringJob ? (
        <p className="mb-3 rounded-xl border border-[var(--line)] bg-black/20 px-3 py-2 text-xs text-[var(--muted)]">
          Đang khôi phục phiên làm việc từ URL…
        </p>
      ) : null}

      {phase === "home" && (
        <HomeGate onCreate={startCreate} onOpen={openProject} busy={busyBrowse === "project"} notice={notice} />
      )}

      {phase === "setup" && (
        <ProjectSetup
          fields={fields}
          setFields={setFields}
          notice={notice}
          busyBrowse={busyBrowse}
          aligning={aligning}
          hasLines={hasLines}
          onBrowse={browseSetup}
          onContinue={submitSetup}
          onRestore={() => void continueRestore()}
          onResumeEdit={resumeEdit}
          onNewProject={startCreate}
        />
      )}

      {phase === "restore" && job && (
        <AudioRestore
          job={job}
          notice={notice}
          onJob={(next) => {
            setJob(next);
            if (next.project) setFields(fieldsFromProject(next.project));
          }}
          onSeparate={async () => {
            setNotice("");
            const response = await fetch(`/api/restore/${job.id}/separate`, { method: "POST" });
            if (!response.ok) {
              setNotice(await readError(response));
              return;
            }
            setJob((current) => (current ? { ...current, status: "separating", error: "" } : current));
          }}
          onPreview={async (settings: RestoreSettings) => {
            setNotice("");
            const response = await fetch(`/api/restore/${job.id}/preview`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(settings),
            });
            if (!response.ok) {
              setNotice(await readError(response));
              return false;
            }
            return true;
          }}
          onExport={async (settings: RestoreSettings, format: string) => {
            setNotice("");
            const response = await fetch(`/api/restore/${job.id}/export`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ ...settings, format }),
            });
            if (!response.ok) {
              setNotice(await readError(response));
              return false;
            }
            const data = (await response.json()) as { project: Project };
            setFields(fieldsFromProject(data.project));
            setJob((current) =>
              current
                ? {
                    ...current,
                    project: data.project,
                    restore: data.project.restore,
                    status: "ready",
                    log: [...current.log, `Đã xuất nhạc nền.`],
                  }
                : current,
            );
            return true;
          }}
          onAlign={() => openAlign("restore")}
          onBack={() => {
            setNotice("");
            setPhase("setup");
          }}
        />
      )}

      {phase === "align" && job?.status !== "running" && job?.status !== "error" && (
        <AlignOptions
          fields={fields}
          setFields={setFields}
          replacesEdits={alignReturn === "edit"}
          notice={notice}
          onStart={startAlign}
          onBack={() => {
            setNotice("");
            setPhase(alignReturn);
          }}
        />
      )}

      {phase === "align" && (job?.status === "running" || job?.status === "error") && (
        <section className="mx-auto max-w-2xl rounded-3xl border border-[var(--line)] bg-[var(--panel)] p-6">
          <p className="text-xs font-semibold tracking-[0.18em] text-[var(--gold)] uppercase">Ghép chữ</p>
          <h2 className="mt-2 text-xl font-semibold">Đang căn lời vào vocal…</h2>
          {job.status === "running" ? (
            <div className="mt-4 space-y-2 rounded-xl border border-[var(--line)] bg-black/20 px-3 py-3">
              <div className="flex items-center justify-between text-xs text-[var(--muted)]">
                <span className="min-w-0 flex-1 truncate pr-3">{alignStep}</span>
                <span className="shrink-0 tabular-nums">{alignClock}</span>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-white/10">
                <div className="h-full w-1/2 animate-pulse rounded-full bg-[var(--gold)]" />
              </div>
              <p className="text-[11px] leading-4 text-[var(--muted)]">
                Whisper đang nghe toàn bộ vocal. Bài dài có thể mất vài phút; log bên dưới cập nhật theo từng bước.
              </p>
              {job.connectionLost ? (
                <p className="rounded-lg border border-amber-900/60 bg-amber-950/30 px-2 py-1.5 text-[11px] leading-4 text-amber-100">
                  Mất kết nối với server Python. Đang thử lại — nếu server đã tắt, hãy chạy lại rồi mở lại dự án.
                </p>
              ) : null}
            </div>
          ) : null}
          <ol className="mt-5 max-h-[28rem] space-y-2 overflow-auto text-sm leading-6 text-[var(--muted)]">
            {job.log.map((line, index) => (
              <li key={`${index}-${line}`}>{line}</li>
            ))}
          </ol>
          {job.status === "error" && (
            <div className="mt-4 space-y-3">
              <p className="text-sm text-red-200">{job.error}</p>
              <div className="flex flex-wrap gap-2">
                {job.lines && (
                  <button
                    type="button"
                    onClick={() => {
                      setJob((current) => (current ? { ...current, status: "editing", error: "" } : current));
                      setPhase("edit");
                    }}
                    className="rounded-2xl bg-[var(--gold)] px-4 py-2 text-sm font-semibold text-[#1a1206]"
                  >
                    Giữ timing cũ
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setNotice(job.error);
                    setJob((current) => (current ? { ...current, status: "ready", error: "" } : current));
                  }}
                  className="rounded-2xl border border-[var(--gold)] px-4 py-2 text-sm text-[var(--gold)]"
                >
                  Chọn lại model
                </button>
                <button
                  type="button"
                  onClick={() => setPhase(alignReturn)}
                  className="rounded-2xl border border-[var(--line)] px-4 py-2 text-sm text-[var(--muted)]"
                >
                  Quay lại
                </button>
              </div>
            </div>
          )}
        </section>
      )}

      {phase === "edit" && !job ? (
        <section className="rounded-2xl border border-dashed border-[var(--line)] bg-[var(--panel)] p-6 text-sm text-[var(--muted)]">
          Đang khôi phục phiên biên tập
          {jobId ? ` (${jobId.slice(0, 8)}…)` : ""}…
        </section>
      ) : null}

      {phase === "edit" && job && !job.lines ? (
        <section className="rounded-2xl border border-[var(--line)] bg-[var(--panel)] p-6 text-sm text-[var(--muted)]">
          Dự án chưa có timing. Quay lại Chuẩn bị để ghép chữ.
        </section>
      ) : null}

      {phase === "edit" && job?.lines && (
        <TimingEditor
          key={job.id}
          jobId={job.id}
          projectPath={fields.project_path || job.project_path || ""}
          initialLines={job.lines}
          locked={rendering}
          exported={exported}
          error={job.status === "error" ? job.error : notice}
          log={job.log}
          outputs={job.outputs}
          defaultOutputDir={fields.output_dir || job.outputs?.directory || ""}
          background={job.background}
          renderPercent={job.render_percent ?? 0}
          openExportRequest={exportRequest}
          onExportRequestHandled={clearExportRequest}
          presentation={mergePresentation(fields.presentation)}
          waveform={mergeWaveform(fields.waveform)}
          outputProfile={fields.output_profile}
          onPresentationSaved={(project) => {
            const next = fieldsFromProject(project);
            if (!project.path) next.project_path = fields.project_path;
            setFields(next);
            setJob((current) => (current ? { ...current, project } : current));
          }}
          onRender={renderVideos}
          onReveal={reveal}
          onBuildBackground={buildBackground}
          onCleanupBackground={cleanupBackground}
          onResumeEditing={resumeEditing}
          onSavedPath={(path) => {
            replaceProjectUrl(router, path, job?.id || "", fields.project_path);
            setFields((current) => ({ ...current, project_path: path }));
            setOpenedProject(path);
            handledParam.current = `p:${path}`;
          }}
          onBrowseOutput={browseExportDir}
          onRealign={() => openAlign("edit")}
          onBack={() => {
            setNotice("");
            setPhase("setup");
          }}
          onFillGaps={() => {
            push({
              tone: "info",
              message: "Bổ sung các file còn thiếu rồi bấm lưu khai báo và vào biên tập.",
            });
            setNotice("");
            setPhase("setup");
          }}
          onNewProject={startCreate}
          exportGaps={job.export_gaps || []}
        />
      )}
    </div>
  );
}
