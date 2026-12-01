// Turn backend and pipeline error text into a short title and an actionable hint for the UI.
// The full technical text stays in the terminal log. Runtime-import free (pure, unit-tested).

export interface FriendlyError {
  title: string;
  hint: string;
}

interface Rule {
  test: RegExp;
  stage?: number;
  error: FriendlyError;
}

const RULES: Rule[] = [
  {
    test: /at least \d+ are needed|too few photos|NC036/i,
    error: {
      title: "Not enough photos",
      hint: "Add photos of the object from different directions: front, back, both sides, above and below.",
    },
  },
  {
    test: /registered too few images|no good initial image pair|valid camera reconstruction|no registered images|INSUFFICIENT_REGISTRATION/i,
    error: {
      title: "Not enough matching photos",
      hint:
        "COLMAP could not match enough photos to work out where they were taken. Add more " +
        "overlapping photos from different directions; keep the object sharp, evenly lit and " +
        "textured (plain or shiny surfaces match poorly).",
    },
  },
  {
    test: /feature[_ ]extraction|FEATURE_EXTRACTION_FAILED|exhaustive_matcher|MATCHING_FAILED/i,
    error: {
      title: "Could not analyse the photos",
      hint: "COLMAP could not extract or match image features. Check that the photos are sharp and not blank, then retry.",
    },
  },
  {
    test: /lease expired|stopped responding/i,
    error: {
      title: "The workstation stopped responding",
      hint: "The GPU worker lost contact during this job. Retry: completed stages are reused when the folder is still on the workstation.",
    },
  },
  {
    test: /snapshot\.msgpack|Instant-NGP training|training failed|CUDA|out of memory/i,
    error: {
      title: "Training failed",
      hint: "Instant-NGP could not train on this job. The terminal has the details; retrying after closing other GPU programs often helps.",
    },
  },
  {
    test: /mesh extraction|mesh generation|contains no geometry|Input mesh is empty/i,
    error: {
      title: "Mesh generation failed",
      hint: "No usable surface could be extracted from the trained model. More photos with better coverage usually help.",
    },
  },
  {
    test: /taubin|cleaned mesh|valid faces remain|mesh cleanup/i,
    error: {
      title: "Mesh cleanup failed",
      hint: "Cleaning the generated mesh failed. The terminal has the details; retrying the job runs the cleanup again.",
    },
  },
  {
    test: /export failed|GLB export|OBJ export|was not written|Unknown export/i,
    error: {
      title: "Export failed",
      hint: "The model could not be written in every format. Retry the job to export again.",
    },
  },
  {
    test: /storage quota|quota is full|storage provider limit/i,
    error: {
      title: "Cloud storage is full",
      hint: "Delete jobs you no longer need to free space, then try again.",
    },
  },
  {
    test: /transfer budget|bandwidth meter|transfers are stopped/i,
    error: {
      title: "Transfer budget used up",
      hint: "Uploads and processing resume when the monthly budget resets.",
    },
  },
  {
    test: /per-job size limit|too large|exceed/i,
    error: {
      title: "Too large",
      hint: "Each photo must be at most 50 MB, and a job's photos must fit the per-job size limit.",
    },
  },
  {
    test: /HEIC|HEIF|not supported|Unsupported format|Not a JPEG or PNG/i,
    error: {
      title: "Unsupported photo format",
      hint: "Use JPEG or PNG photos (set the camera to JPEG / Most Compatible).",
    },
  },
  {
    test: /authentication required|not authori[sz]ed|\b401\b|forbidden|\b403\b/i,
    error: {
      title: "Not authorised",
      hint: "This site could not authenticate with the NeuralCanvas API. It is a deployment configuration problem; contact the owner.",
    },
  },
  {
    test: /could not be reached|Failed to fetch|NetworkError|network|timed out|connection/i,
    error: {
      title: "Connection problem",
      hint: "The request did not reach the server. It is retried when the connection is back.",
    },
  },
  {
    test: /cancel/i,
    error: {
      title: "Cancelled",
      hint: "Start the job again to continue from its completed stages.",
    },
  },
];

const STAGE_NAMES: Record<number, string> = {
  1: "Upload",
  2: "Background removal",
  3: "Camera estimation",
  4: "Reconstruction",
  5: "Mesh generation",
  6: "Mesh cleanup",
  7: "Export",
};

export function explainError(
  message: string | null | undefined,
  stageId?: number | null,
): FriendlyError {
  const text = message ?? "";
  for (const rule of RULES) {
    if (rule.test.test(text)) return rule.error;
  }
  if (stageId && STAGE_NAMES[stageId]) {
    return {
      title: `${STAGE_NAMES[stageId]} failed`,
      hint: "The terminal log has the details. Retry the job; completed stages are not repeated.",
    };
  }
  return {
    title: "Something went wrong",
    hint: "The terminal log has the details. Try again in a moment.",
  };
}

/**
 * Error text that is safe to show: no bearer or transfer tokens, no signed URLs, no host paths,
 * and bounded in length. (The backend already avoids these; this is a second line of defence.)
 */
export function safeDetail(message: string | null | undefined, max = 300): string {
  let text = (message ?? "").trim();
  text = text.replace(/Bearer\s+\S+/gi, "Bearer …");
  text = text.replace(/\bnc[tdw]_[A-Za-z0-9_-]{8,}/g, "…");
  text = text.replace(/https?:\/\/[^\s"']+\?[^\s"']*/g, (url) => url.split("?")[0]);
  // Filesystem paths only (a path at the start or after a space), not the path part of a URL.
  text = text.replace(/(^|\s)(?:\/[A-Za-z0-9._-]+){3,}/g, "$1…");
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}
