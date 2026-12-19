import { createFileRoute, Link } from "@tanstack/react-router";
import { Fragment, type ReactNode } from "react";
import {
  AlertTriangle,
  BarChart3,
  BookOpen,
  Boxes,
  Camera,
  CheckCircle2,
  Download,
  FolderOpen,
  Gauge,
  History,
  Lightbulb,
  ListChecks,
  ShieldCheck,
  Sparkles,
  TerminalSquare,
  XCircle,
  Server,
  Info,
} from "lucide-react";
import { PageHeader, Panel } from "@/components/ui-pro/Panel";
import { LocalBackendNotice } from "@/components/shell/BackendNotices";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { OWNER_CONTACT_EMAIL, PIPELINE_STEP_NAMES } from "@/lib/constants";
import { CLEANUP_EXPORT_LABELS } from "@/lib/meshSelection";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/guide")({
  component: GuidePage,
  head: () => ({
    meta: [
      { title: "Guide — NeuralCanvas" },
      {
        name: "description",
        content:
          "How to photograph an object, run the seven-stage reconstruction pipeline, read the mesh diagnostics and cleanup result, and export your 3D model.",
      },
    ],
  }),
});

const SECTIONS = [
  { group: "Introduction", id: "what", label: "What NeuralCanvas does" },
  { group: "Introduction", id: "how", label: "From photos to a 3D model" },
  { group: "Introduction", id: "photos", label: "Photos, formats and limits" },
  {
    group: "Getting started",
    id: "availability",
    label: CLOUD_MODE ? "Status: API and workstation" : "When the backend is available",
  },
  { group: "Getting started", id: "upload", label: "Create a job and upload" },
  { group: "The pipeline", id: "stages", label: "The seven pipeline stages" },
  { group: "Monitoring", id: "monitor", label: "Job status, progress and logs" },
  { group: "Monitoring", id: "stats", label: "Hardware and training statistics" },
  { group: "Monitoring", id: "metrics", label: "Job metrics and what they mean" },
  { group: "Mesh quality", id: "diagnostics", label: "Diagnostics and cleanup safety" },
  { group: "Viewing and exporting", id: "viewer", label: "Inspecting the model" },
  { group: "Viewing and exporting", id: "export", label: "Exporting GLB, OBJ and PLY" },
  { group: "Reference", id: "workspace", label: "History, Compare and Settings" },
  { group: "Reference", id: "troubleshooting", label: "Troubleshooting" },
  { group: "Reference", id: "tips", label: "Tips for better results" },
  { group: "Reference", id: "limits", label: "Current limitations" },
] as const;

const LINK = "text-violet underline-offset-2 hover:underline";

function scrollToSection(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function GuidePage() {
  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        eyebrow="Getting started"
        title="How to use NeuralCanvas"
        description="A walkthrough from photographing an object to downloading a 3D model, including how to read the mesh checks. No 3D or machine-learning experience needed."
        actions={
          <Link
            to="/"
            className="inline-flex h-9 items-center gap-2 rounded-sm border border-bronze/60 bg-gradient-to-b from-bronze/24 to-bronze/8 px-3.5 text-sm font-semibold uppercase tracking-[0.07em] text-bronze transition-colors hover:border-bronze/85 hover:from-bronze/32 hover:to-bronze/14"
          >
            Open the dashboard
          </Link>
        }
      />

      <div className="grid grid-cols-[minmax(0,1fr)] gap-6 p-4 sm:p-6 lg:grid-cols-[240px_minmax(0,1fr)]">
        <nav aria-label="Guide sections" className="min-w-0 lg:sticky lg:top-4 lg:self-start">
          <div className="label-caps mb-2 hidden lg:block">On this page</div>
          <ol className="flex gap-1.5 overflow-x-auto pb-1 lg:flex-col lg:gap-0.5 lg:overflow-visible">
            {SECTIONS.map((section, index) => (
              <Fragment key={section.id}>
                {(index === 0 || SECTIONS[index - 1].group !== section.group) && (
                  <li
                    aria-hidden
                    className="mono hidden px-2.5 pt-3 pb-1 text-2xs uppercase tracking-widest text-violet first:pt-0 lg:block"
                  >
                    {section.group}
                  </li>
                )}
                <li className="shrink-0">
                  <a
                    href={`#${section.id}`}
                    onClick={(event) => {
                      event.preventDefault();
                      scrollToSection(section.id);
                    }}
                    className="flex items-center gap-2 rounded-sm border border-border px-2.5 py-1.5 text-sm whitespace-nowrap pointer-coarse:min-h-11 text-muted-foreground lg:whitespace-normal transition-colors hover:bg-surface-2 hover:text-ivory lg:border-transparent"
                  >
                    <span className="mono text-2xs text-subtle">
                      {String(index + 1).padStart(2, "0")}
                    </span>
                    {section.label}
                  </a>
                </li>
              </Fragment>
            ))}
          </ol>
        </nav>

        <article className="min-w-0 space-y-6 text-base leading-relaxed text-foreground">
          <LocalBackendNotice />

          {/* ── A. Introduction ─────────────────────────────────────────────── */}

          <Section id="what" icon={Sparkles} title="What NeuralCanvas does">
            <p>
              NeuralCanvas turns a set of ordinary photographs of an object into a 3D model you can
              rotate, inspect and download. You photograph something from all sides (a shoe, a mug,
              a sculpture), upload the photos, and the app works out where each photo was taken
              from, learns the object&apos;s shape and colour, and builds a coloured triangle mesh
              from it. The mesh is checked, tidied up where that is safe, and offered as GLB, OBJ
              and PLY files.
            </p>
            {CLOUD_MODE ? (
              <p>
                The website and its API (the server that keeps track of jobs, photos and finished
                models) are hosted online. The reconstruction itself needs an NVIDIA graphics card,
                so it runs on the project owner&apos;s own computer, the{" "}
                <strong>GPU workstation</strong>, which collects waiting jobs from the API while it
                is switched on. Your photos are stored privately online until the workstation picks
                the job up, and the finished models are stored there afterwards.
              </p>
            ) : (
              <p>
                In local mode the website talks directly to a NeuralCanvas backend (normally on the
                same computer), which stores the jobs on its disk and runs the reconstruction on its
                NVIDIA GPU. No cloud storage or paid services are involved.
              </p>
            )}
            <p>
              A reconstruction takes a while. On the 4 GB RTX 2050 laptop GPU this project is
              developed on, training alone has taken roughly 20–30 minutes per object in testing;
              camera estimation and meshing add a few more. Other hardware and photo sets will
              differ.
            </p>
            <Callout tone="info" title="One mode today">
              NeuralCanvas currently has one workflow: <strong>photos → 3D model</strong>, using the
              Instant-NGP engine. A <strong>Text-to-3D</strong> engine is listed in the engine
              picker as a work in progress: it is not available yet and no jobs can be created with
              it.
            </Callout>
          </Section>

          <Section id="how" icon={Lightbulb} title="From photos to a 3D model">
            <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_260px] md:items-center">
              <div className="space-y-3">
                <p>
                  Every photo shows the object from one viewpoint. On its own, a single photo cannot
                  tell how deep anything is. With many overlapping photos, the same surface details
                  appear in several images from slightly different angles, and that difference
                  reveals depth, much like your two eyes do. That is why{" "}
                  <strong>overlap between neighbouring photos</strong> matters so much: photos that
                  share nothing with the others cannot be placed.
                </p>
                <p>
                  NeuralCanvas first finds where each photo was taken from (with{" "}
                  <strong>COLMAP</strong>). It then trains a <strong>NeRF</strong> (Neural Radiance
                  Field): a small neural network that learns, for any point in space, what colour it
                  is and whether anything solid is there, by comparing its predictions with your
                  photos until they match. NeuralCanvas uses <strong>Instant-NGP</strong>, an NVIDIA
                  implementation that trains a NeRF in minutes rather than hours.
                </p>
                <p>
                  Finally the trained NeRF is sampled on a 3D grid inside a box around the object,
                  and the boundary between empty and solid space is turned into triangles (the{" "}
                  <em>marching cubes</em> step). That mesh is what you inspect and download.
                </p>
              </div>
              <CameraRingDiagram />
            </div>
          </Section>

          <Section id="photos" icon={Camera} title="Photos, formats and limits">
            <p>
              The quality of the result depends far more on the photos than on any setting. Aim for{" "}
              <strong>roughly 60–150 sharp photos</strong> taken in one or two full circles around
              the object; small or simple objects can work with fewer.
            </p>
            <div className="grid gap-3 md:grid-cols-2">
              <DoList
                title="Do"
                items={[
                  "Walk around the object, taking a photo every few steps so neighbouring photos overlap by well over half.",
                  "Take a second, higher circle looking slightly down, so the top is covered too.",
                  "Keep the whole object in frame and roughly centred.",
                  "Use even, constant lighting; overcast daylight or a bright room is ideal.",
                  "Keep the camera steady and the object perfectly still.",
                  "Use a plain, uncluttered background that contrasts with the object.",
                ]}
              />
              <DontList
                title="Avoid"
                items={[
                  "Blurry photos: motion blur or missed focus confuses camera estimation.",
                  "Changing the lighting, flash, or moving shadows between shots.",
                  "Many near-identical photos from the same spot; they add no new information.",
                  "Gaps: any side no photo sees will be guessed or missing.",
                  "Transparent, mirror-like or very shiny objects; reflections look different from every angle.",
                  "Plain, textureless surfaces with no detail to match (add a patterned mat underneath).",
                ]}
              />
            </div>
            <Callout tone="info" title="Formats and limits">
              JPG, JPEG or PNG only, up to 50 MB and 40 megapixels per image; PNGs with transparency
              are accepted. A job needs <strong>at least 6 photos</strong> before reconstruction can
              start, but six is a minimum, not a recommendation, and does not guarantee a good
              model. Large selections are uploaded in batches, so there is no fixed limit on the
              number you pick
              {CLOUD_MODE ? "; online, a job can hold up to 500 MB of photos" : ""}. HEIC/HEIF (the
              iPhone and Samsung &ldquo;high efficiency&rdquo; format), WebP and RAW files are
              refused: switch the camera to JPEG (&ldquo;Most compatible&rdquo; on iPhone) or
              convert them first.
            </Callout>
            <p>
              <strong>On a phone</strong>, use <strong>Take photos</strong> to open the camera, or{" "}
              <strong>Choose from gallery</strong>. The <strong>Photograph the object</strong>{" "}
              checklist suggests six directions (front, both sides, back, top and a low angle) and
              counts your photos. Photos you take are kept in the browser until they are uploaded,
              so reloading the page does not lose them.
            </p>
          </Section>

          {/* ── B. Getting started ──────────────────────────────────────────── */}

          <Section
            id="availability"
            icon={Server}
            title={
              CLOUD_MODE
                ? "Status: the API and the GPU workstation"
                : "When the backend is available"
            }
          >
            {CLOUD_MODE ? <CloudAvailability /> : <LocalAvailability />}
          </Section>

          <Section id="upload" icon={FolderOpen} title="Create a job and upload your photos">
            <Steps
              steps={[
                <>
                  Open the{" "}
                  <Link to="/" className={LINK}>
                    Dashboard
                  </Link>
                  . A <strong>job</strong> is one reconstruction: its photos, progress, logs and
                  results are kept together.
                </>,
                <>
                  Check the engine picker shows <strong>Instant-NGP</strong> (the default, set in
                  Settings → Reconstruction), then click <strong>Create New Job</strong>. To come
                  back to earlier work, use the <strong>Continue existing job</strong> menu, a job
                  under <strong>Recent</strong> in the sidebar, or the play button next to a job on
                  the{" "}
                  <Link to="/jobs" className={LINK}>
                    Jobs
                  </Link>{" "}
                  page.
                </>,
                <>
                  Drag your photos (or a whole folder; sub-folders are included) onto the{" "}
                  <strong>Ingest</strong> area, or use <strong>Browse files</strong> /{" "}
                  <strong>Browse folder</strong>. Files are checked before they are sent, a progress
                  bar shows the upload, and thumbnails appear when it finishes.
                </>,
                <>
                  If a notice says some uploads are <strong>unfinished</strong>, add the same files
                  again: the job will not start until every photo has arrived intact.
                </>,
                <>
                  Click <strong>Start Reconstruction</strong> (or{" "}
                  <strong>Run remaining stages</strong> on the Pipeline panel). The stages then run
                  one after another without further input.
                </>,
                ...(CLOUD_MODE
                  ? [
                      <>
                        The job joins the <strong>queue</strong>. The GPU workstation runs one job
                        at a time, in the order they were started. The Queue panel and the header
                        show your position, how many jobs are ahead and, once enough jobs have
                        finished, a rough wait. You can close the page; the job keeps its place.
                      </>,
                    ]
                  : []),
              ]}
            />
            {CLOUD_MODE && (
              <Callout tone="info" title="When the workstation is offline">
                You can still create jobs, upload photos and press Start: the job waits in the queue
                as <strong>Queued</strong> and starts automatically when the workstation comes
                online. There is no wait estimate while it is offline.
              </Callout>
            )}
            <Screenshot
              name="upload"
              alt="The Ingest panel: drop zone, engine picker, photo checklist and uploaded thumbnails"
            />
          </Section>

          {/* ── C. Pipeline ─────────────────────────────────────────────────── */}

          <Section id="stages" icon={ListChecks} title="The seven pipeline stages">
            <PipelineDiagram />
            <ol className="mt-4 grid gap-3 md:grid-cols-2">
              {STAGE_DETAILS.map((stage, index) => (
                <li key={stage.title} className="nc-tile rounded-sm border border-border p-4">
                  <div className="flex items-baseline gap-2">
                    <span className="mono text-xs text-bronze">
                      {String(index + 1).padStart(2, "0")}
                    </span>
                    <span className="text-base font-medium text-ivory">{stage.title}</span>
                  </div>
                  <p className="mt-1.5 text-sm text-muted-foreground">{stage.body}</p>
                </li>
              ))}
            </ol>
          </Section>

          {/* ── D. Monitoring ───────────────────────────────────────────────── */}

          <Section id="monitor" icon={TerminalSquare} title="Job status, progress and logs">
            <ul className="list-disc space-y-1.5 pl-5">
              <li>
                The <strong>Pipeline</strong> panel on the Dashboard shows each stage with a
                progress bar and a status badge. Click a stage row to see the log lines from that
                stage.
              </li>
              <li>
                The top bar shows the active job and which stage is running (for example{" "}
                <span className="mono">Step 4 / 7 · Reconstruction</span>).
              </li>
              <li>
                The{" "}
                <Link to="/jobs" className={LINK}>
                  Jobs
                </Link>{" "}
                page lists every job with its status and progress; use it to filter, continue or
                delete jobs.
              </li>
              <li>
                The <strong>Terminal</strong> at the bottom streams every log line live. You can
                search it, copy it, clear the display (the saved history is kept) and jump to the
                newest line. Training prints a line every 5% with the current loss.
              </li>
              <li>
                A job&apos;s status is one of: <Badge>Waiting</Badge> (not finished, nothing
                running),{" "}
                {CLOUD_MODE && (
                  <>
                    <Badge>Queued</Badge> (waiting for the GPU workstation),{" "}
                  </>
                )}
                <Badge>Running</Badge>, <Badge>Completed</Badge> (all seven stages done) or{" "}
                <Badge tone="destructive">Failed</Badge> (a stage stopped with an error; hover the
                job to see it). These come from the saved pipeline state, so they stay correct after
                a restart.
              </li>
            </ul>
            {CLOUD_MODE ? (
              <Callout tone="info" title="If the workstation goes offline during a run">
                The job is not marked as failed. It goes back to the queue, waiting for the
                workstation, and continues from its completed stages when the workstation returns
                (the stage that was interrupted starts again). <strong>Cancel</strong> stops a run;
                pausing and running single stages are only available in local mode.
              </Callout>
            ) : (
              <Callout tone="warning" title="Keep the backend running">
                A run executes inside the backend process. Stopping or restarting the backend during
                a run interrupts it; the job then shows <strong>Waiting</strong> and you can start
                it again from the interrupted stage.
              </Callout>
            )}
            <Screenshot name="pipeline" alt="Pipeline panel with all seven stages completed" />
          </Section>

          <Section id="stats" icon={Gauge} title="Hardware and training statistics">
            <dl className="grid gap-3 md:grid-cols-2">
              {STAT_DETAILS.map((stat) => (
                <div key={stat.term} className="nc-tile rounded-sm border border-border p-4">
                  <dt className="label-caps">{stat.term}</dt>
                  <dd className="mt-1 text-sm text-muted-foreground">{stat.body}</dd>
                </div>
              ))}
            </dl>
            <Callout tone="info" title="“Not recorded” and “Not evaluated”">
              NeuralCanvas never fills a card with a guess. <strong>Not recorded</strong> means the
              value was not captured for that run (for example a timing that older runs did not
              save). <strong>Not evaluated</strong> means the measurement is not part of the
              pipeline at all (PSNR). A real zero is shown as 0.
            </Callout>
            <Screenshot name="snapshot" alt="Pipeline Snapshot card with training statistics" />
          </Section>

          <Section id="metrics" icon={BarChart3} title="Job metrics and what they mean">
            <p>
              Every job has a metrics page that collects what was measured for it, from the photos
              to the exported mesh. Open it with the <strong>Metrics</strong> button on the{" "}
              <Link to="/jobs" className={LINK}>
                Jobs
              </Link>{" "}
              and{" "}
              <Link to="/history" className={LINK}>
                History
              </Link>{" "}
              pages, or with <strong>Full metrics</strong> on the dashboard&apos;s Technical summary
              and the viewer&apos;s Technical panel. The page is grouped into Quality, Dataset,
              Training, Performance, Mesh, and Cleanup &amp; export; each group can be collapsed.
              Metrics are saved with the job, so they survive a page refresh or a backend restart.
            </p>
            <dl className="grid gap-3 md:grid-cols-2">
              {METRIC_DETAILS.map((metric) => (
                <div key={metric.term} className="nc-tile rounded-sm border border-border p-4">
                  <dt className="label-caps">{metric.term}</dt>
                  <dd className="mt-1 text-sm text-muted-foreground">{metric.body}</dd>
                </div>
              ))}
            </dl>
            <Screenshot
              name="metrics"
              alt="Job metrics page with headline values, the training-loss chart and the quality section"
            />
            <Callout tone="info" title="Older jobs">
              Jobs that ran before metrics were recorded show what can still be read back from their
              files (for example the training log and the COLMAP model); those values are labelled{" "}
              <em>older run</em>. Anything that was never saved, such as stage timings or the GPU
              used, reads <strong>Not recorded</strong> and is never estimated.
            </Callout>
          </Section>

          {/* ── E. Mesh diagnostics and cleanup safety ──────────────────────── */}

          <Section id="diagnostics" icon={ShieldCheck} title="Mesh diagnostics and cleanup safety">
            <p>
              A fresh mesh from Stage 5 is rarely perfect. Common problems are{" "}
              <strong>clipping</strong> (part of the object cut off flat because it reached the edge
              of the box the mesh was extracted in), <strong>floaters</strong> (small loose pieces
              of &ldquo;noise&rdquo; hovering around the object), <strong>holes</strong> (open edges
              in the surface) and <strong>non-manifold edges</strong> (places where the surface
              folds onto itself). NeuralCanvas checks for these, tidies up what it safely can, and
              tells you what it did.
            </p>

            <h3 className="pt-1 text-md font-semibold text-ivory">1 · The clipping check</h3>
            <p>
              Right after Stage 5 builds the mesh, NeuralCanvas compares it with the box it was
              extracted in. Open edges lying on a face of that box are the signature of clipping.
              The check only reads the mesh; it never changes it. The result is written to the
              terminal as a <span className="mono">Clipping check:</span> line (and saved next to
              the mesh), and Stage 6 repeats it for the mesh before and after cleanup:
            </p>
            <dl className="grid gap-2 sm:grid-cols-2">
              {CLIPPING_VERDICTS.map((verdict) => (
                <div key={verdict.term} className="nc-tile rounded-sm border border-border p-3">
                  <dt className="mono text-sm text-teal">{verdict.term}</dt>
                  <dd className="mt-1 text-sm text-muted-foreground">{verdict.body}</dd>
                </div>
              ))}
            </dl>
            <Screenshot
              name="clipping-log"
              alt="Terminal filtered on “Clipping check”, showing a mesh reported as clipped before and after cleanup"
            />
            <p className="text-sm text-muted-foreground">
              Clipping cannot be repaired afterwards: the missing part was never reconstructed. The
              result also appears in the <strong>Mesh</strong> section of the job&apos;s{" "}
              <a href="#metrics" className={LINK}>
                metrics page
              </a>{" "}
              and in the viewer&apos;s Technical panel.
            </p>

            <h3 className="pt-1 text-md font-semibold text-ivory">2 · What cleanup does</h3>
            <p>
              Stage 6 runs on every reconstruction. It repairs broken triangles, removes small
              disconnected pieces (fewer than 12 triangles by default), smooths the surface slightly
              with Taubin smoothing (which avoids shrinking) and simplifies very dense meshes (over
              50,000 triangles). Larger loose pieces are kept, because they may be real parts of the
              object. The original Stage 5 mesh is always kept untouched next to the cleaned one.
            </p>

            <h3 className="pt-1 text-md font-semibold text-ivory">3 · The safety check</h3>
            <p>
              Smoothing and simplifying can damage a surface, especially a thin or already clipped
              one: they can tear new holes or fold edges together. So before a cleaned mesh is used,
              NeuralCanvas counts open edges, holes and non-manifold edges in the original mesh,
              after floater removal, and in the cleaned result. If the cleaned result has{" "}
              <strong>more</strong> of any of these, cleanup is <strong>rejected</strong>. Problems
              the mesh already had do not count against cleanup. A rejected result is kept on the
              {CLOUD_MODE ? " workstation" : " backend machine"} for inspection but is never offered
              for download, and the original Stage 5 mesh is exported instead.
            </p>
            <Screenshot
              name="cleanup-log"
              alt="Terminal filtered on “safety gate”, showing a cleanup rejected for new holes and non-manifold edges and the original mesh exported instead"
            />

            <h3 className="pt-1 text-md font-semibold text-ivory">4 · Reading the result</h3>
            <p>
              The Viewer&apos;s <strong>Inspector</strong> shows the outcome in its{" "}
              <strong>Cleanup</strong> row, and its <strong>Export</strong> section says which mesh
              you are downloading. Where there is more to say, <strong>Details</strong> lists the
              reasons.
            </p>
            <Screenshot
              name="cleanup"
              className="max-w-xs"
              alt="Viewer Export section reading “Cleanup rejected — original mesh exported”, with the safety-check details expanded"
            />
            <dl className="space-y-2">
              {CLEANUP_RESULTS.map((result) => (
                <div
                  key={result.state}
                  className="nc-tile grid gap-1 rounded-sm border border-border p-3 sm:grid-cols-[minmax(0,17rem)_minmax(0,1fr)] sm:gap-3"
                >
                  <dt>
                    <span className="text-sm font-medium text-ivory">
                      {CLEANUP_EXPORT_LABELS[result.state].label}
                    </span>
                    <span className="mono ml-2 text-2xs uppercase tracking-widest text-subtle">
                      {CLEANUP_EXPORT_LABELS[result.state].short}
                    </span>
                  </dt>
                  <dd className="text-sm text-muted-foreground">{result.body}</dd>
                </div>
              ))}
            </dl>
            <Callout tone="warning" title="Cleanup is conservative, not magic">
              &ldquo;Accepted&rdquo; means cleanup did not make the surface worse; it does not mean
              the mesh is flawless. Cleanup cannot fill areas no photo covered, restore clipped
              parts or remove large wrong pieces, and the original mesh may be the better choice for
              some uses. Better photos remain the most effective fix.
            </Callout>
          </Section>

          {/* ── F. Viewing and exporting ────────────────────────────────────── */}

          <Section id="viewer" icon={Boxes} title="Inspecting the model in the viewer">
            <Steps
              steps={[
                <>
                  Open{" "}
                  <Link to="/viewer" className={LINK}>
                    Viewer
                  </Link>{" "}
                  and pick a job from the list on the left.
                </>,
                <>
                  <strong>3D Model</strong> shows the mesh. <strong>Drag</strong> to rotate,{" "}
                  <strong>scroll</strong> to zoom and <strong>right-drag</strong> to pan (on a touch
                  screen: one finger rotates, two fingers zoom and pan). <strong>Reset</strong>{" "}
                  returns the camera to its starting view.
                </>,
                <>
                  <strong>Wire</strong> shows the triangles, <strong>Stats</strong> the vertex and
                  face counts, <strong>Full</strong> goes full screen and <strong>Snapshot</strong>{" "}
                  saves the current view as an image.
                </>,
                <>
                  Switch between <strong>Cleaned</strong> (after Stage 6) and{" "}
                  <strong>Original</strong> (straight from Stage 5) to compare them. When cleanup
                  was rejected, failed or has not run, or its files are unavailable, only the{" "}
                  <strong>Original</strong> mesh is available.
                </>,
                <>
                  <strong>Original Images</strong> and <strong>Masked Images</strong> show your
                  photos before and after background removal. That is the quickest way to spot a
                  photo where part of the object was cut away.
                  {CLOUD_MODE &&
                    " Masked images are not stored online, so only the originals are shown here."}
                </>,
              ]}
            />
            <Screenshot
              name="viewer"
              alt="Viewer showing a reconstructed chair mesh, the toolbar and the inspector"
            />
          </Section>

          <Section id="export" icon={Download} title="Exporting GLB, OBJ and PLY">
            <p>
              When Stage 7 finishes, the Inspector&apos;s <strong>Export</strong> section offers the
              mesh you are viewing as <strong>GLB</strong>, <strong>OBJ</strong> and{" "}
              <strong>PLY</strong>; while the cleaned mesh is shown, an <strong>Original:</strong>{" "}
              line underneath links the Stage 5 files too. <strong>Export mesh</strong> at the top
              of the Viewer downloads the GLB directly. The exported mesh is the cleaned one when
              cleanup was accepted, and the original Stage 5 mesh otherwise; the panel always says
              which. Every download is checked on the {CLOUD_MODE ? "server" : "backend"} first, so
              a missing or damaged file is reported instead of being served.
            </p>
            <div className="grid gap-3 sm:grid-cols-3">
              <FormatCard
                name="GLB"
                body="Best for most uses: web viewers, Blender, game engines. One file with colours."
              />
              <FormatCard
                name="OBJ"
                body="Widely supported by 3D tools. Colours are stored per vertex, which some tools ignore."
              />
              <FormatCard
                name="PLY"
                body="Common in 3D scanning and point-cloud tools. Keeps vertex colours."
              />
            </div>
            <p className="text-sm text-muted-foreground">
              Models are coloured per vertex rather than with image textures (no UV texture maps).
            </p>
          </Section>

          {/* ── G. History, settings and troubleshooting ────────────────────── */}

          <Section id="workspace" icon={History} title="History, Compare and Settings">
            <ul className="list-disc space-y-1.5 pl-5">
              <li>
                <Link to="/history" className={LINK}>
                  History
                </Link>{" "}
                lists every completed, failed and cancelled job with when it finished (or why it
                failed), its training time, final loss and available exports.{" "}
                <strong>Export report (CSV)</strong> downloads the list as a spreadsheet.
              </li>
              <li>
                <Link to="/compare" className={LINK}>
                  Compare
                </Link>{" "}
                puts two to four jobs side by side: training and pipeline time, final training loss,
                registration, photo count, peak VRAM, mesh size, clipping and the cleanup decision.
                Values that were not recorded are labelled and left out of the bars. Training loss
                is only a rough guide across jobs, because each job is measured on its own photos.
                Comparing engines on the same photos is still <strong>Coming soon</strong>.
              </li>
              <li>
                <Link to="/settings" className={LINK}>
                  Settings
                </Link>{" "}
                has four sections: <strong>Connection</strong> (
                {CLOUD_MODE
                  ? "API status and storage use; there is nothing to configure"
                  : "the backend URL"}
                ), <strong>Reconstruction</strong> (the default engine and the backend&apos;s
                read-only pipeline parameters), <strong>Interface</strong> (theme, dense tables,
                terminal on launch) and <strong>About</strong>. Settings are saved in this browser.
              </li>
              <li>
                <strong>Theme:</strong> choose <strong>Light</strong>, <strong>Dark</strong> or{" "}
                <strong>System</strong> (follows your device) with the switcher in the top bar, or
                in Settings → Interface. The 3D viewport keeps neutral colours in both themes so the
                model&apos;s own colours are not tinted.
              </li>
            </ul>
          </Section>

          <Section
            id="troubleshooting"
            icon={AlertTriangle}
            title="Common errors and troubleshooting"
          >
            <div className="space-y-2">
              {TROUBLESHOOTING.map((item) => (
                <details
                  key={item.problem}
                  className="group nc-tile rounded-sm border border-border p-4 open:bg-surface-2"
                >
                  <summary className="cursor-pointer list-none text-base font-medium text-ivory marker:hidden">
                    <span className="mr-2 inline-block text-bronze transition-transform duration-200 group-open:rotate-90">
                      ›
                    </span>
                    {item.problem}
                  </summary>
                  <div className="mt-2 space-y-1 pl-5 text-sm text-muted-foreground">
                    {item.fix}
                  </div>
                </details>
              ))}
            </div>
          </Section>

          <Section id="tips" icon={CheckCircle2} title="Tips for better reconstructions">
            <ul className="list-disc space-y-1.5 pl-5">
              <li>
                Fill most of the frame with the object; small objects in big photos lose detail.
              </li>
              <li>Two or three circles at different heights beat one circle with many photos.</li>
              <li>
                Put the object on a textured, non-shiny surface so cameras have detail to lock on
                to.
              </li>
              <li>
                Check the Masked Images tab after Stage 2; re-shoot photos where the object was cut
                away.
              </li>
              <li>
                The underside of an object resting on a table is never photographed, so it will be
                guessed; flip the object and shoot a second set if it matters.
              </li>
              <li>
                Start with a medium set (60–100 photos) to check your setup before shooting
                hundreds.
              </li>
            </ul>
            <div className="flex flex-wrap gap-2 pt-1">
              <Link
                to="/"
                className="inline-flex h-9 items-center gap-2 rounded-sm border border-bronze/60 bg-gradient-to-b from-bronze/24 to-bronze/8 px-3.5 text-sm font-semibold uppercase tracking-[0.07em] text-bronze transition-colors hover:border-bronze/85 hover:from-bronze/32 hover:to-bronze/14"
              >
                Start a reconstruction
              </Link>
              <Link
                to="/viewer"
                className="inline-flex h-9 items-center gap-2 rounded-sm border border-border-strong px-3.5 text-sm font-semibold uppercase tracking-[0.07em] text-ivory transition-colors hover:bg-surface-2"
              >
                Open the viewer
              </Link>
            </div>
          </Section>

          <Section id="limits" icon={Info} title="Current limitations">
            <ul className="list-disc space-y-1.5 pl-5">
              <li>
                One workflow only: photos → 3D model with Instant-NGP. Text-to-3D and engine
                comparison are listed as work in progress and cannot be used yet.
              </li>
              {CLOUD_MODE ? (
                <>
                  <li>
                    Reconstruction only happens while the GPU workstation is online, one job at a
                    time. Wait estimates are rough guides, not start times.
                  </li>
                  <li>
                    After a quiet period the API takes about a minute to wake up, so the first page
                    load can be slow.
                  </li>
                  <li>
                    Pausing, running a single stage and the Masked Images tab are only available in
                    local mode.
                  </li>
                </>
              ) : (
                <li>
                  One reconstruction at a time is recommended: two runs at once can exhaust a small
                  GPU.
                </li>
              )}
              <li>
                Models have per-vertex colours, not image textures. Sides no photo shows are guessed
                or missing, and transparent or shiny objects rarely reconstruct well.
              </li>
              <li>Cleanup settings can only be changed in the backend configuration.</li>
              <li>
                Image-quality scores (PSNR, SSIM, LPIPS) are not measured: every photo is used for
                training, so there are no held-out views to score against.
              </li>
            </ul>
          </Section>
        </article>
      </div>
    </div>
  );
}

function LocalAvailability() {
  return (
    <>
      <p>
        NeuralCanvas has two parts. The <strong>website</strong> you are looking at runs in your
        browser. The <strong>backend</strong> is the program that actually does the work: it stores
        jobs, receives photos and runs the reconstruction on a graphics card. That backend runs on
        the project owner&apos;s own laptop rather than on a server that is always on.
      </p>
      <p>
        So reconstruction only works while that laptop is switched on and the backend is running.
        When it isn&apos;t, everything that needs it pauses: creating jobs, uploading photos,
        running the pipeline, opening, viewing and deleting jobs, and the statistics. Pages such as
        this Guide, Settings and the layout of the app keep working.
      </p>
      <ul className="list-disc space-y-1 pl-5">
        <li>
          The indicator in the top bar shows <strong>Backend connected</strong>,{" "}
          <strong>Connecting…</strong> or <strong>Reconnecting…</strong> (a check is in progress or
          one just failed) and <strong>Backend disconnected</strong> (several checks in a row
          failed). <strong>You&apos;re offline</strong> means this device has no internet
          connection.
        </li>
        <li>
          A single missed check is never treated as offline: the site retries a few times first, and
          keeps checking in the background while the tab is open.
        </li>
        <li>
          When the backend comes back, the indicator turns green and the controls re-enable on their
          own. You don&apos;t need to reload the page.
        </li>
      </ul>
      <Callout tone="info" title="Need the backend switched on?">
        While the backend is offline, a notice at the top of the app shows how to reach the project
        owner (<span className="select-text">{OWNER_CONTACT_EMAIL}</span>) if you need it enabled
        for your work.
      </Callout>
    </>
  );
}

function CloudAvailability() {
  return (
    <>
      <p>
        NeuralCanvas has three parts. The <strong>website</strong> and its <strong>API</strong> (the
        server that stores jobs, photos and finished models) are online all the time. The{" "}
        <strong>GPU workstation</strong>, the project owner&apos;s computer that does the actual
        reconstruction, is only online while the owner has it running. The top bar shows the API and
        the workstation separately:
      </p>
      <dl className="grid gap-3 md:grid-cols-2">
        <div className="nc-tile rounded-sm border border-border p-4">
          <dt className="label-caps">API (left)</dt>
          <dd className="mt-1 space-y-1 text-sm text-muted-foreground">
            <p>
              <strong>API connected</strong> (green): the website can reach its server.{" "}
              <strong>Connecting…</strong> / <strong>Reconnecting…</strong> (amber): checking or
              retrying, often while the server wakes up. <strong>API disconnected</strong> (red):
              several checks failed. <strong>You&apos;re offline</strong>: your device has no
              internet.
            </p>
          </dd>
        </div>
        <div className="nc-tile rounded-sm border border-border p-4">
          <dt className="label-caps">GPU workstation (right)</dt>
          <dd className="mt-1 space-y-1 text-sm text-muted-foreground">
            <p>
              <strong>Worker online</strong> (green): ready to reconstruct.{" "}
              <strong>Waiting for workstation</strong> (amber): it is offline; jobs wait in the
              queue. <strong>Workstation busy</strong> (amber): its GPU is in use; jobs start after.{" "}
              <strong>Worker error</strong> (red): it cannot take jobs and says why.{" "}
              <strong>Workstation unknown</strong>: shown while the API cannot be reached.
            </p>
          </dd>
        </div>
      </dl>
      <p>
        On a phone the two indicators are shortened to <strong>API</strong> and <strong>GPU</strong>
        ; tap them for details, including when the workstation last reported in. Everything updates
        on its own; you don&apos;t need to reload the page.
      </p>
      <Callout tone="info" title="What works while the workstation is offline">
        Creating jobs, uploading photos, starting jobs (they wait in the queue), the job list,
        viewing and downloading finished models, and deleting jobs all keep working. Only the
        reconstruction itself waits. If you need the workstation switched on, contact the project
        owner at <span className="select-text">{OWNER_CONTACT_EMAIL}</span>.
      </Callout>
    </>
  );
}

const STAGE_DETAILS = [
  {
    title: PIPELINE_STEP_NAMES[0],
    body: "Ingestion and validation: every photo is checked by its actual content (not just its file name) for format, size and resolution, then saved into the job with a thumbnail. Unreadable or unsupported files are refused with the reason.",
  },
  {
    title: PIPELINE_STEP_NAMES[1],
    body: "Segmentation and masking: each photo is cut out from its background with rembg, so the model learns the object rather than the room.",
  },
  {
    title: PIPELINE_STEP_NAMES[2],
    body: "COLMAP finds matching details between photos and works out where the camera stood for each one. It stops with a clear error if too few photos can be placed.",
  },
  {
    title: PIPELINE_STEP_NAMES[3],
    body: "Instant-NGP training: the NeRF learns the object from your photos and camera positions (35,000 steps by default). This is the longest stage and uses the GPU.",
  },
  {
    title: PIPELINE_STEP_NAMES[4],
    body: "Mesh extraction: the trained NeRF is sampled on a 3D grid inside its box and turned into a coloured triangle mesh (marching cubes). A read-only clipping check then reports whether the box cut the object.",
  },
  {
    title: PIPELINE_STEP_NAMES[5],
    body: "Cleanup and safety check: the mesh is repaired, tiny floating pieces are removed, the surface is smoothed and very dense meshes are simplified. If the result has new holes or folded edges, cleanup is rejected and the original mesh is kept.",
  },
  {
    title: PIPELINE_STEP_NAMES[6],
    body: "Export: the mesh files are verified and offered for download as GLB, OBJ and PLY: the cleaned mesh when cleanup was accepted, the original Stage 5 mesh otherwise.",
  },
];

/** Values of the Stage 5 clipping check, as printed in the "Clipping check:" log line. */
const CLIPPING_VERDICTS = [
  { term: "clear", body: "Nothing comes near the edge of the box; no clipping." },
  {
    term: "floaters_at_box",
    body: "Only small loose pieces touch or are cut by the box; the object itself is intact.",
  },
  {
    term: "near_box",
    body: "The object comes within one grid cell of the box without being cut. Worth a look.",
  },
  {
    term: "clipped",
    body: "A significant part of the object is cut open by the box; that part is missing from the model.",
  },
  {
    term: "box_mismatch",
    body: "The mesh does not fit the recorded box, so clipping cannot be judged.",
  },
  {
    term: "box_unknown",
    body: "The box was not available; only holes and folded edges are counted.",
  },
  { term: "empty", body: "The mesh has no usable triangles." },
];

/** Plain-language meaning of each cleanup result label (labels come from meshSelection). */
const CLEANUP_RESULTS = [
  { state: "accepted", body: "Cleanup passed the safety check; the cleaned mesh is exported." },
  {
    state: "rejected",
    body: "Cleanup would have added holes or folded edges, so the original Stage 5 mesh is exported. Details lists what the check found.",
  },
  {
    state: "failed",
    body: "Cleanup could not finish (for example an unreadable mesh); the original mesh is exported. Details and the terminal have the error.",
  },
  {
    state: "not_run",
    body: "Stage 6 has not run on the current mesh yet (for example after Stage 5 was run again).",
  },
  {
    state: "unavailable",
    body: "Cleanup succeeded, but its files failed the download check (for example a file is missing or damaged). Details names the file; running cleanup again rewrites them.",
  },
] as const;

const METRIC_DETAILS = [
  {
    term: "PSNR · SSIM · LPIPS",
    body: "Image-quality scores that compare renders of the model with photos it was not trained on. Every photo is used for training and no evaluation renders are made, so they read “Not evaluated”. They are never estimated from the training loss.",
  },
  {
    term: "Training loss",
    body: "How far the model's renders are from its own training photos, averaged over recent steps (lower is better). The chart uses a log scale. It shows the fit improving, but a low loss does not prove the model looks right from new angles, and losses from different photo sets are not directly comparable.",
  },
  {
    term: "Registration",
    body: "The share of background-removed photos that COLMAP could place in 3D (registered ÷ eligible). Stage 3 fails below 50%. Photos that are not registered do not contribute to the model.",
  },
  {
    term: "Reprojection error · sparse points",
    body: "From COLMAP's camera solve: the mean distance in pixels between where a 3D point projects and where it was seen (under about 1 px is good), the number of 3D points, and how many photos see each point on average.",
  },
  {
    term: "Stage durations",
    body: "Measured start-to-finish time of each stage, with the slowest highlighted. Processing time adds stages 2–7 and is only shown when all of them were timed; otherwise it reads “Incomplete”.",
  },
  {
    term: "Mesh topology",
    body: "Open edges are the borders of holes; non-manifold edges are where more than two triangles meet. Connected pieces and the largest piece's share show how fragmented the mesh is. Degenerate faces are zero-area triangles.",
  },
  {
    term: "Cleanup decision",
    body: "Accepted: the cleaned mesh passed the safety gate and is exported. Rejected: cleanup would have opened new holes or non-manifold edges, so the original Stage 5 mesh is exported instead, with the reasons listed. “Before the safety gate” marks older runs where no gate decision was recorded.",
  },
  {
    term: "Configured vs measured",
    body: "Values tagged CONFIG are the backend's current settings (training steps, mesh grid resolution, density threshold), not measurements from the run. Measured values come from the job itself.",
  },
];

const STAT_DETAILS = [
  {
    term: "Hardware · Runtime",
    body: CLOUD_MODE
      ? "CPU and GPU use, GPU memory (VRAM), driver and CUDA version as last reported by the GPU workstation (it reports when it starts, when its state changes and at least every 5 minutes). While it is offline these read Waiting for workstation or Unavailable, never old values."
      : "Live CPU and GPU utilisation, GPU memory (VRAM), driver, CUDA version and temperatures, read from the backend machine every 1.5 s while the dashboard is open.",
  },
  {
    term: "Loss (train)",
    body: "How far the NeRF's predictions are from your photos at the end of training. Lower is better; it should fall steadily during a healthy run.",
  },
  {
    term: "Throughput",
    body: "Training speed in steps per second. It depends on your GPU and on how much of the scene is occupied.",
  },
  {
    term: "Checkpoints",
    body: "How many trained-model snapshots were saved (normally 1, the final one).",
  },
  {
    term: "Peak VRAM",
    body: "The most GPU memory the training process used. Useful for knowing how much headroom your card has.",
  },
  {
    term: "Training time · Pipeline time",
    body: "Training time is Stage 4 alone. Pipeline time adds up the measured run time of stages 2–7 (Upload depends on you, and idle time between runs is not counted).",
  },
  {
    term: "Active jobs · Completed · 7d",
    body: "Active counts only jobs that are running or queued. Completed · 7d counts jobs that finished in the last seven days.",
  },
  {
    term: "Median PSNR",
    body: "An image-quality score. The pipeline does not compute it yet, so it reads “Not evaluated”.",
  },
];

const CLOUD_TROUBLESHOOTING: { problem: string; fix: ReactNode; local?: boolean }[] = [
  {
    problem: "The header shows “Waiting for workstation” and my job stays Queued",
    fix: (
      <p>
        The website and API are working, but the GPU workstation is off or its worker is not
        running. Nothing is lost: the job starts by itself when the workstation comes online. If you
        need it soon, contact the project owner at{" "}
        <span className="select-text">{OWNER_CONTACT_EMAIL}</span>.
      </p>
    ),
  },
  {
    problem: "The header shows “API disconnected” or “Reconnecting…”",
    fix: (
      <p>
        The website cannot reach its server. After a quiet period the server sleeps and takes about
        a minute to wake up; the page keeps retrying and recovers on its own. Running jobs are not
        affected. “You're offline” means your own device has lost its internet connection.
      </p>
    ),
  },
  {
    problem: "Instant-NGP shows “Waiting for workstation” in the status panel",
    fix: (
      <p>
        Engine readiness is reported by the workstation, so it is unknown while the workstation is
        offline. It changes to Ready (or shows a real problem) shortly after the workstation
        connects; you don&apos;t need to reload the page.
      </p>
    ),
  },
  {
    problem: "“Workstation busy” or “Worker error”",
    fix: (
      <p>
        Busy means the workstation is running other work on its GPU; your job starts after it. A
        worker error comes with the workstation&apos;s own reason (for example too little free disk
        space) and needs the owner to fix it; queued jobs keep their place.
      </p>
    ),
  },
  {
    problem: "Start is not available",
    fix: (
      <p>
        A job needs at least 6 uploaded photos before it can start. Uploads and new jobs can also be
        paused for a while when the service&apos;s storage or monthly transfer allowance is used up;
        a notice at the top of the page says so.
      </p>
    ),
  },
];

/** `local`: fixes that need access to the backend machine, so they are not shown in cloud mode. */
const ALL_TROUBLESHOOTING: { problem: string; fix: ReactNode; local?: boolean }[] = [
  {
    local: true,
    problem: "The badge says “Disconnected” or nothing loads",
    fix: (
      <>
        <p>
          The web page cannot reach the backend. Make sure the backend is running (see the README)
          and that Settings → Performance → Backend URL points to it (default{" "}
          <span className="mono">http://localhost:8000</span>).
        </p>
      </>
    ),
  },
  {
    local: true,
    problem: "“COLMAP is unavailable” in Camera Estimation",
    fix: (
      <p>
        COLMAP is not installed or the backend cannot find it. Install COLMAP or set{" "}
        <span className="mono">COLMAP_BINARY</span> in <span className="mono">backend/.env</span> to
        the full path of the executable, restart the backend, then retry the job.
      </p>
    ),
  },
  {
    problem: "Camera estimation failed: too few images registered",
    fix: (
      <p>
        COLMAP could not place enough of your photos
        {CLOUD_MODE ? " (the workstation already retries this stage once)" : ""}. Usually the photos
        overlap too little, are blurry, or show a plain surface with no detail. Add photos between
        existing ones, re-shoot blurry ones, or put the object on a textured mat.
      </p>
    ),
  },
  {
    local: true,
    problem: "Instant-NGP is “not ready” or reports a Python version mismatch",
    fix: (
      <p>
        The backend must run Instant-NGP with the same Python version it was built for. Set{" "}
        <span className="mono">INSTANT_NGP_PYTHON</span> in{" "}
        <span className="mono">backend/.env</span> to the full path of that interpreter (for example
        the backend's own <span className="mono">.venv/bin/python</span>) and restart the backend.
      </p>
    ),
  },
  {
    problem: "CUDA out of memory during training",
    fix: (
      <p>
        The GPU ran out of memory (the workstation&apos;s GPU has 4 GB). Use fewer or smaller photos
        (around 800–1600 px wide is plenty)
        {CLOUD_MODE
          ? "."
          : ", close other programs using the GPU (games, other renderers, browsers with heavy WebGL pages), and do not run two reconstructions at once."}
      </p>
    ),
  },
  {
    problem: "Parts of the object are missing",
    fix: (
      <p>
        Check the Masked Images tab: background removal sometimes cuts away thin or low-contrast
        parts. Also make sure some photos actually see the missing side. Re-shoot with a contrasting
        background and better coverage.
      </p>
    ),
  },
  {
    problem: "The mesh has many small fragments or a rough surface",
    fix: (
      <p>
        Compare the Cleaned and Original meshes in the viewer; cleanup removes the smallest pieces.
        Remaining fragments usually come from reflections, background clutter or areas few photos
        cover. Better photos help most.
      </p>
    ),
  },
  {
    problem: "Cleanup was rejected or the model is cut off flat on one side",
    fix: (
      <>
        <p>
          A rejected cleanup is a safety measure, not an error: the original mesh is exported and is
          usually fine to use. Open Details in the Viewer&apos;s Export section to see why.
        </p>
        <p>
          A flat cut through the object is clipping: search the terminal for{" "}
          <span className="mono">Clipping check</span>. Clipping usually means the object was not
          centred, or the camera circle did not surround it well; re-shooting with the object in the
          middle of every photo helps most.
        </p>
      </>
    ),
  },
  {
    problem: "Some uploads are unfinished",
    fix: (
      <p>
        A connection drop can leave files half-uploaded. The Dashboard names them; add the same
        files again and the job becomes ready to start. Nothing already uploaded is lost.
      </p>
    ),
  },
  {
    problem: "An upload is rejected",
    fix: (
      <p>
        Only JPG, JPEG and PNG are accepted, each up to 50 MB and 40 megapixels
        {CLOUD_MODE ? ", and up to 500 MB of photos per job" : ""}. HEIC, WebP and RAW photos are
        refused with advice on converting them. The message names the file and the reason.
      </p>
    ),
  },
  {
    problem: "Training takes a long time",
    fix: (
      <p>
        Training (35,000 steps) took roughly 20–30 minutes per object on the project&apos;s
        entry-level 4 GB laptop GPU; that is normal. The Training line in the terminal shows the
        progress percentage.
      </p>
    ),
  },
];

const TROUBLESHOOTING = CLOUD_MODE
  ? [...CLOUD_TROUBLESHOOTING, ...ALL_TROUBLESHOOTING.filter((item) => !item.local)]
  : ALL_TROUBLESHOOTING;

function Section({
  id,
  icon: Icon,
  title,
  children,
}: {
  id: string;
  icon: typeof BookOpen;
  title: string;
  children: ReactNode;
}) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="scroll-mt-4">
      <Panel bodyClassName="space-y-3 p-4 sm:p-5">
        <h2
          id={`${id}-title`}
          className="flex items-center gap-2.5 text-lg font-semibold tracking-tight text-ivory"
        >
          <span className="grid h-7 w-7 shrink-0 place-items-center rounded-sm border border-violet/40 bg-violet/10">
            <Icon className="h-3.5 w-3.5 text-violet" strokeWidth={1.7} />
          </span>
          {title}
        </h2>
        {children}
      </Panel>
    </section>
  );
}

function Callout({
  tone,
  title,
  children,
}: {
  tone: "info" | "warning";
  title: string;
  children: ReactNode;
}) {
  return (
    <div
      className={cn(
        "rounded-sm border p-3 text-sm",
        tone === "info" ? "border-info/40 bg-info/8" : "border-warning/45 bg-warning/8",
      )}
    >
      <div className={cn("label-caps mb-1", tone === "info" ? "!text-info" : "!text-warning")}>
        {title}
      </div>
      <div className="text-muted-foreground">{children}</div>
    </div>
  );
}

function Steps({ steps }: { steps: ReactNode[] }) {
  return (
    <ol className="space-y-2.5">
      {steps.map((step, index) => (
        <li key={index} className="flex gap-3">
          <span className="mono grid h-6 w-6 shrink-0 place-items-center rounded-full border border-bronze/50 bg-bronze/10 text-xs text-bronze">
            {index + 1}
          </span>
          <div className="pt-0.5">{step}</div>
        </li>
      ))}
    </ol>
  );
}

function DoList({ title, items }: { title: string; items: string[] }) {
  return (
    <div className="rounded-sm border border-success/35 bg-success/6 p-3">
      <div className="label-caps mb-2 !text-success">{title}</div>
      <ul className="space-y-1.5">
        {items.map((item) => (
          <li key={item} className="flex gap-2 text-sm">
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" strokeWidth={1.8} />
            {item}
          </li>
        ))}
      </ul>
    </div>
  );
}

function DontList({ title, items }: { title: string; items: string[] }) {
  return (
    <div className="rounded-sm border border-destructive/35 bg-destructive/6 p-3">
      <div className="label-caps mb-2 !text-destructive">{title}</div>
      <ul className="space-y-1.5">
        {items.map((item) => (
          <li key={item} className="flex gap-2 text-sm">
            <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" strokeWidth={1.8} />
            {item}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Badge({ children, tone }: { children: ReactNode; tone?: "destructive" }) {
  return (
    <span
      className={cn(
        "mono rounded-sm border px-1.5 py-px text-2xs uppercase tracking-widest",
        tone === "destructive"
          ? "border-destructive/40 text-destructive"
          : "border-border-strong text-muted-foreground",
      )}
    >
      {children}
    </span>
  );
}

function FormatCard({ name, body }: { name: string; body: string }) {
  return (
    <div className="nc-tile rounded-sm border border-border p-4">
      <div className="mono text-md text-teal">.{name.toLowerCase()}</div>
      <p className="mt-1 text-sm text-muted-foreground">{body}</p>
    </div>
  );
}

/** Real screenshot of the running app, in the variant matching the current theme. */
function Screenshot({ name, alt, className }: { name: string; alt: string; className?: string }) {
  return (
    <figure
      className={cn("overflow-hidden rounded-sm border border-border bg-viewport", className)}
    >
      <img
        src={`/guide/${name}-light.png`}
        alt={alt}
        loading="lazy"
        className="block w-full dark:hidden"
      />
      <img
        src={`/guide/${name}-dark.png`}
        alt={alt}
        loading="lazy"
        className="hidden w-full dark:block"
      />
    </figure>
  );
}

function CameraRingDiagram() {
  const cameras = Array.from({ length: 10 }, (_, i) => (i / 10) * Math.PI * 2);
  return (
    <svg
      viewBox="0 0 240 200"
      role="img"
      aria-label="Diagram: cameras placed in a ring around an object, each pointing at it"
      className="w-full text-bronze"
    >
      <ellipse
        cx="120"
        cy="105"
        rx="92"
        ry="62"
        fill="none"
        stroke="currentColor"
        strokeOpacity="0.25"
        strokeDasharray="3 4"
      />
      {cameras.map((angle) => {
        const x = 120 + Math.cos(angle) * 92;
        const y = 105 + Math.sin(angle) * 62;
        return (
          <g key={angle}>
            <line x1={x} y1={y} x2="120" y2="100" stroke="currentColor" strokeOpacity="0.18" />
            <rect
              x={x - 7}
              y={y - 5}
              width="14"
              height="10"
              rx="2"
              fill="var(--color-surface-3)"
              stroke="currentColor"
              strokeWidth="1.2"
            />
          </g>
        );
      })}
      <path
        d="M104 118 l16 -34 l16 34 z"
        fill="var(--color-bronze)"
        fillOpacity="0.25"
        stroke="currentColor"
        strokeWidth="1.4"
      />
      <text
        x="120"
        y="194"
        textAnchor="middle"
        className="mono"
        fontSize="10"
        fill="var(--color-subtle)"
      >
        overlapping views around the object
      </text>
    </svg>
  );
}

function PipelineDiagram() {
  return (
    <div className="overflow-x-auto pb-1">
      <ol className="flex min-w-[640px] items-center gap-1.5" aria-label="Pipeline order">
        {PIPELINE_STEP_NAMES.map((name, index) => (
          <li key={name} className="flex flex-1 items-center gap-1.5">
            <div className="flex-1 rounded-sm border border-bronze/40 bg-bronze/8 px-2 py-2 text-center">
              <div className="mono text-2xs text-bronze">{String(index + 1).padStart(2, "0")}</div>
              <div className="mt-0.5 text-xs leading-tight text-ivory">{name}</div>
            </div>
            {index < PIPELINE_STEP_NAMES.length - 1 && (
              <span aria-hidden className="text-subtle">
                →
              </span>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}
