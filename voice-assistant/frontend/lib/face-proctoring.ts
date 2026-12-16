import {
  FaceLandmarker,
  FilesetResolver,
  type NormalizedLandmark,
} from "@mediapipe/tasks-vision";

export interface BrowserFaceAnalysis {
  face_detected: boolean;
  face_count: number;
  confidence: number;
  attention_score: number;
  engagement_level: "high" | "medium" | "low";
  eye_state: string;
  eye_tracking: {
    eye_state: string;
    eye_tracking: string;
    eye_aspect_ratio: number;
    screen_distance: number;
  };
  head_pose: {
    looking_at_screen: boolean;
    head_pose: string;
    gaze_distance: number;
  };
  multiple_faces: {
    face_count: number;
    multiple_faces_detected: boolean;
  };
  suspicious_behavior: string[];
  recommendations: string[];
}

const WASM_BASE_URL =
  "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision/wasm";
const FACE_LANDMARKER_MODEL_URL =
  "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task";

let landmarkerPromise: Promise<FaceLandmarker> | null = null;

export async function getFaceLandmarker(): Promise<FaceLandmarker> {
  if (!landmarkerPromise) {
    landmarkerPromise = (async () => {
      const vision = await FilesetResolver.forVisionTasks(WASM_BASE_URL);
      try {
        return await FaceLandmarker.createFromOptions(vision, {
          baseOptions: {
            modelAssetPath: FACE_LANDMARKER_MODEL_URL,
            delegate: "GPU",
          },
          runningMode: "VIDEO",
          numFaces: 4,
        });
      } catch {
        return await FaceLandmarker.createFromOptions(vision, {
          baseOptions: {
            modelAssetPath: FACE_LANDMARKER_MODEL_URL,
            delegate: "CPU",
          },
          runningMode: "VIDEO",
          numFaces: 4,
        });
      }
    })().catch((err) => {
      landmarkerPromise = null;
      throw err;
    });
  }
  return landmarkerPromise;
}

function euclidean(a: NormalizedLandmark, b: NormalizedLandmark): number {
  const dx = a.x - b.x;
  const dy = a.y - b.y;
  return Math.hypot(dx, dy);
}

function computeEar(
  landmarks: NormalizedLandmark[],
  indices: [number, number, number, number],
): number {
  const [p0, p1, p2, p3] = indices.map((i) => landmarks[i]);
  if (!p0 || !p1 || !p2 || !p3) return 0.3;
  const vertical = euclidean(p1, p3);
  const horizontal = euclidean(p0, p2);
  return horizontal > 0 ? vertical / horizontal : 0.3;
}

export function analyzeVideoFrame(
  landmarker: FaceLandmarker,
  video: HTMLVideoElement,
  timestampMs: number,
): BrowserFaceAnalysis {
  const result = landmarker.detectForVideo(video, timestampMs);
  const faces = result.faceLandmarks ?? [];
  const faceCount = faces.length;

  if (faceCount === 0) {
    return {
      face_detected: false,
      face_count: 0,
      confidence: 0,
      attention_score: 0,
      engagement_level: "low",
      eye_state: "unknown",
      eye_tracking: {
        eye_state: "unknown",
        eye_tracking: "unknown",
        eye_aspect_ratio: 0,
        screen_distance: 0,
      },
      head_pose: {
        looking_at_screen: false,
        head_pose: "unknown",
        gaze_distance: 1,
      },
      multiple_faces: {
        face_count: 0,
        multiple_faces_detected: false,
      },
      suspicious_behavior: ["No face detected"],
      recommendations: ["Keep your face centered in the camera frame"],
    };
  }

  const primary = faces[0];
  const leftEar = computeEar(primary, [33, 159, 133, 145]);
  const rightEar = computeEar(primary, [263, 386, 362, 374]);
  const avgEar = (leftEar + rightEar) / 2;

  const eyeState =
    avgEar < 0.18 ? "closed" : avgEar < 0.23 ? "blinking" : "open";

  const nose = primary[1];
  const leftEye = primary[33];
  const rightEye = primary[263];
  const eyeMidX = leftEye && rightEye ? (leftEye.x + rightEye.x) / 2 : 0.5;
  const eyeMidY = leftEye && rightEye ? (leftEye.y + rightEye.y) / 2 : 0.5;

  const distToCenter = Math.hypot(eyeMidX - 0.5, eyeMidY - 0.5);
  const yawOffset = nose ? Math.abs(nose.x - eyeMidX) : 0;
  const lookingAtScreen = distToCenter < 0.28 && yawOffset < 0.08;

  let attentionScore = 0.9;
  if (!lookingAtScreen) attentionScore -= 0.4;
  if (eyeState === "closed") attentionScore -= 0.25;
  if (faceCount > 1) attentionScore -= 0.35;
  attentionScore = Math.max(0, Math.min(1, Number(attentionScore.toFixed(2))));

  const engagementLevel: "high" | "medium" | "low" =
    attentionScore >= 0.75 ? "high" : attentionScore >= 0.45 ? "medium" : "low";

  const suspicious: string[] = [];
  const recommendations: string[] = [];
  if (faceCount > 1) {
    suspicious.push("Multiple faces detected");
    recommendations.push("Ensure only the candidate is visible on camera");
  }
  if (!lookingAtScreen) {
    suspicious.push("Looking away from screen");
    recommendations.push("Maintain focus on the interview screen");
  }

  return {
    face_detected: true,
    face_count: faceCount,
    confidence: 0.95,
    attention_score: attentionScore,
    engagement_level: engagementLevel,
    eye_state: eyeState,
    eye_tracking: {
      eye_state: eyeState,
      eye_tracking: lookingAtScreen ? "looking_at_screen" : "looking_away",
      eye_aspect_ratio: Number(avgEar.toFixed(3)),
      screen_distance: Number(distToCenter.toFixed(3)),
    },
    head_pose: {
      looking_at_screen: lookingAtScreen,
      head_pose: lookingAtScreen ? "centered" : "looking_away",
      gaze_distance: Number(distToCenter.toFixed(3)),
    },
    multiple_faces: {
      face_count: faceCount,
      multiple_faces_detected: faceCount > 1,
    },
    suspicious_behavior: suspicious,
    recommendations,
  };
}
