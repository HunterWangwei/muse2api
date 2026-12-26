// ============================================================================
// New API 任务插件：Muse2API（非官方，适配 Muse 图片/视频 1.0 & 2.0）
// 项目地址：https://github.com/HunterWangwei/muse2api
//
// 协议说明：
// - 图片模型（muse-image / muse-image-2.0）：接入 /v1/images/generations 与 /v1/images/edits
// - 视频模型（muse-video / muse-video-2.0）：接入 /v1/videos
// - 对话模型（muse-spark）：不属于异步任务，直接在 New API 建普通 OpenAI 渠道指向 muse2api 即可
//
// 更新日志：
// - v2.1.3 (2026-12-26)
//   1. 为图片任务补全制品支持（listArtifacts / buildContentRequest），New API 任务日志可直接预览和下载生成的图片。
//   2. 在 parseTaskResult 与 render 中双保险拼接绝对媒体 URL，即使上游未生效 MUSE2API_PUBLIC_BASE 也不会返回相对路径导致前端黑图。
// - v2.1.2 (2026-12-26)
//   1. 在 parseSubmitResponse 中为图片任务 ID 增加 "img__" 标记并在 buildQueryRequest 剥离，彻底解决宿主轮询缺少上下文时误打 /v1/videos/{id} 报 404（Upstream task not found）的问题。
//   2. 生图请求不再向上游透传 response_format=b64_json，避免超大 Base64 塞入任务表，统一由 New API 宿主拉取图片 URL 后按需转码。
// - v2.1.1 (2026-12-26)
//   1. 新增兼容 muse-image-2.0 与 muse-video-2.0 模型，防止回退到内置 sora 插件。
//   2. 视频时长放宽至 4–30 秒任意整数（默认 6 秒），补充透传 video_mode 与 image_url 参考图字段。
//   3. 视频计费参数同时暴露 seconds（按秒）与 requests（按次），便于按秒或按次自由定价。
//   4. 增强图片/视频上下文判断（优先判定 video，避免 image_to_video 被误判为图片任务），规范 baseUrl 末尾斜杠。
// - v2.0.0
//   1. 初始版本：基于 czg86389-hub/muse2api，支持 muse-image 与 muse-video。
// ============================================================================

const IMAGE_MODELS = ["muse-image", "muse-image-2.0"];
const VIDEO_MODELS = ["muse-video", "muse-video-2.0"];
const IMAGE_ACTIONS = ["generate", "edit", "image_generate", "image_edit", "text_to_image", "image_to_image"];
const IMAGE_TASK_PREFIX = "img__";

// muse2api 上游限制：单次请求最多 10 个参考文件，单个文件不超过 40 MiB。
const MAX_REFERENCES = 10;
const MAX_REFERENCE_BYTES = 40 * 1024 * 1024;

// Muse Video 2.0 支持 4–30 秒任意整数时长；未传时默认 6 秒。
const MIN_VIDEO_SECONDS = 4;
const MAX_VIDEO_SECONDS = 30;
const DEFAULT_VIDEO_SECONDS = 6;

// 图片计费字段定义（muse2api 每次请求生成 1 张图）。
const IMAGE_USAGE_SCHEMA = {
  image_count: {
    type: "number",
    unit: "count",
    unitLabel: { en: "image", zh: "张", "zh-TW": "張" },
    description: { en: "Image generation unit price", zh: "图片生成单价", "zh-TW": "圖片生成單價" },
  },
};

// 视频计费字段定义：支持按秒（seconds）或按次（requests）计费。
const VIDEO_USAGE_SCHEMA = {
  seconds: {
    type: "number",
    unit: "second",
    description: { en: "Video generation per-second price", zh: "视频按秒单价", "zh-TW": "影片按秒單價" },
  },
  requests: {
    type: "number",
    unit: "count",
    unitLabel: { en: "request", zh: "次", "zh-TW": "次" },
    description: { en: "Video generation per-request price", zh: "视频按次单价", "zh-TW": "影片按次單價" },
  },
};

export const meta = {
  apiVersion: 1,
  key: "muse2api",
  name: "Muse2API",
  icon: "text:MU",
  description: {
    en: "Muse image and video generation (v1 & v2.0) through a muse2api service",
    zh: "通过 muse2api 服务调用 Muse 图片与视频生成（兼容 2.0）",
    "zh-TW": "透過 muse2api 服務呼叫 Muse 圖片與影片生成（相容 2.0）",
  },
  version: "2.1.3",
  author: { name: "HunterWangwei", url: "https://github.com/HunterWangwei/muse2api" },
  website: "https://github.com/HunterWangwei/muse2api",
  models: IMAGE_MODELS.concat(VIDEO_MODELS),
  fetchMode: "per_task",
  usageSchema: VIDEO_USAGE_SCHEMA,
  usageExamples: [
    { label: "6s", facts: { seconds: 6, requests: 1 } },
    { label: "10s", facts: { seconds: 10, requests: 1 } },
  ],
  usageProfiles: [
    {
      models: IMAGE_MODELS,
      schema: IMAGE_USAGE_SCHEMA,
      examples: [{ label: "1 image", facts: { image_count: 1 } }],
    },
  ],
  protocols: [
    { name: "openai_image", models: IMAGE_MODELS },
    { name: "openai_video", models: VIDEO_MODELS },
  ],
};

function trimmed(value) {
  return typeof value === "string" ? value.trim() : "";
}

function plainObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : null;
}

// 兼容对象本身或 JSON 字符串形式的上下文数据。
function parseMaybeObject(value) {
  const obj = plainObject(value);
  if (obj) return obj;
  if (typeof value === "string" && value.trim().startsWith("{")) {
    try {
      return plainObject(JSON.parse(value));
    } catch (_err) {
      return null;
    }
  }
  return null;
}

// 拼接渠道根地址与接口路径，自动去除根地址末尾多余斜杠。
function joinURL(baseUrl, path) {
  return trimmed(baseUrl).replace(/\/+$/, "") + path;
}

// 从完整 URL 中提取协议与主机部分（例如 https://muse.example.com）。
function originOf(url) {
  const match = trimmed(url).match(/^(https?:\/\/[^/?#]+)/i);
  return match ? match[1] : "";
}

// 去掉内部用于标识图片任务的 "img__" 前缀，还原上游真实 task_id。
function stripImageTaskPrefix(taskId) {
  const raw = trimmed(taskId);
  return raw.startsWith(IMAGE_TASK_PREFIX) ? raw.slice(IMAGE_TASK_PREFIX.length) : raw;
}

// 检查上下文或任务对象中是否带有图片任务前缀标记。
function hasImageTaskPrefix(ctx) {
  const c = plainObject(ctx) || {};
  const task = plainObject(c.task) || {};
  const ids = [c.taskId, c.task_id, c.id, task.taskId, task.task_id, task.id];
  for (const id of ids) {
    if (trimmed(id).startsWith(IMAGE_TASK_PREFIX)) return true;
  }
  return false;
}

// 在提交、轮询、结果解析、制品列出和完工计费各环节统一判断当前任务是否属于图片任务：
// 1. 优先识别 taskId 中的 "img__" 前缀，即使宿主在轮询上下文中未透传 action/model/state 也能准确路由。
// 2. 始终先判断 video 再判断 image，避免图生视频（image_to_video）被误判为图片任务。
function isImageContext(ctx, extraData) {
  if (hasImageTaskPrefix(ctx)) return true;

  const c = plainObject(ctx) || {};
  const task = plainObject(c.task) || {};

  const st = parseMaybeObject(c.state) || parseMaybeObject(task.state);
  if (st) {
    if (trimmed(st.kind) === "image") return true;
    if (trimmed(st.kind) === "video") return false;
  }

  const protocol = (trimmed(c.protocol) || trimmed(task.protocol)).toLowerCase();
  if (protocol) {
    if (protocol.includes("video")) return false;
    if (protocol.includes("image")) return true;
  }

  const action = (trimmed(c.action) || trimmed(task.action)).toLowerCase();
  if (action) {
    if (action.includes("video")) return false;
    if (IMAGE_ACTIONS.includes(action) || action.includes("image") || action.includes("img")) return true;
  }

  const model = (trimmed(c.model) || trimmed(c.upstreamModel) || trimmed(task.model) || trimmed(task.upstreamModel)).toLowerCase();
  if (model) {
    if (VIDEO_MODELS.includes(model) || model.includes("video")) return false;
    if (IMAGE_MODELS.includes(model) || model.includes("image") || model.includes("img")) return true;
  }

  const td =
    parseMaybeObject(extraData) ||
    parseMaybeObject(c.taskData) ||
    parseMaybeObject(c.data) ||
    parseMaybeObject(task.data) ||
    {};
  if (trimmed(td.object) === "video.task" || trimmed(td.kind) === "video") return false;
  if (trimmed(td.object) === "image.task" || trimmed(td.kind) === "image") return true;
  return false;
}

// 统一读取 JSON 或 multipart/form-data 请求体为字段对象；listFields 中的字段允许在表单里重复传入。
function requestFields(body, listFields) {
  if (body && body.kind === "json") {
    const req = plainObject(body.value);
    if (!req) throw new Error("request body must be a JSON object");
    return { req: req, files: [] };
  }
  if (body && body.kind === "multipart") {
    const req = {};
    const fields = body.fields || {};
    for (const name of Object.keys(fields)) {
      const values = fields[name] || [];
      if (listFields.includes(name)) req[name] = values.slice();
      else if (values.length > 1) throw new Error(name + " must be provided once");
      else req[name] = values[0];
    }
    return { req: req, files: body.files || [] };
  }
  throw new Error("JSON or multipart body required");
}

// 解析单个参考素材项：支持 URL、data URL、Base64 字符串，或带 url / image_url / video_url / audio_url 的对象。
function referenceValue(item, name) {
  if (typeof item === "string" && trimmed(item)) return trimmed(item);
  const object = plainObject(item);
  if (object) {
    for (const key of ["url", "image_url", "video_url", "audio_url"]) {
      let value = object[key];
      if (plainObject(value)) value = value.url;
      if (trimmed(value)) return trimmed(value);
    }
  }
  throw new Error(name + " must contain URLs, data URLs or Base64 strings");
}

function referenceList(value, name) {
  if (value === undefined || value === null || value === "") return [];
  return (Array.isArray(value) ? value : [value]).map(function (item) {
    return referenceValue(item, name);
  });
}

// 收集参考素材并归类到 muse2api 支持的 images / videos / audios / files 四个数组，同时兼容历史单图字段。
function references(req, files) {
  const refs = {
    images: referenceList(req.images, "images").concat(
      referenceList(req.image, "image"),
      referenceList(req.image_url, "image_url"),
      referenceList(req.input_reference, "input_reference"),
      referenceList(req.reference_image, "reference_image"),
    ),
    videos: referenceList(req.videos, "videos"),
    audios: referenceList(req.audios, "audios"),
    files: referenceList(req.files, "files"),
  };
  const fileFields = {
    image: "images",
    "image[]": "images",
    images: "images",
    input_reference: "images",
    video: "videos",
    audio: "audios",
    file: "files",
  };
  for (const file of files) {
    const target = fileFields[file.field];
    if (!target) throw new Error("unexpected file field: " + file.field);
    if (file.size > MAX_REFERENCE_BYTES) throw new Error(file.field + " must not exceed 40 MiB");
    const placeholder = { __fileRef: file.ref, encoding: "dataUrl", maxBytes: MAX_REFERENCE_BYTES };
    if (trimmed(file.mimeType)) placeholder.mimeType = trimmed(file.mimeType);
    refs[target].push(placeholder);
  }
  const total = refs.images.length + refs.videos.length + refs.audios.length + refs.files.length;
  if (total > MAX_REFERENCES) throw new Error("at most " + MAX_REFERENCES + " reference files are allowed");
  return { refs: refs, total: total };
}

function applyReferences(requestBody, refs) {
  for (const key of ["images", "videos", "audios", "files"]) {
    if (refs[key].length) requestBody[key] = refs[key];
  }
}

function copyStrings(requestBody, req, names) {
  for (const name of names) {
    if (req[name] === undefined || req[name] === null) continue;
    if (typeof req[name] !== "string") throw new Error(name + " must be a string");
    if (trimmed(req[name])) requestBody[name] = trimmed(req[name]);
  }
}

// 解析并校验视频时长（支持 seconds 或 duration 参数，范围 4–30 秒，缺省 6 秒）。
function videoSeconds(req) {
  const raw = req.seconds !== undefined ? req.seconds : req.duration;
  if (raw === undefined || raw === null || raw === "") return DEFAULT_VIDEO_SECONDS;
  const seconds = typeof raw === "string" ? Number(raw.trim()) : Number(raw);
  if (!Number.isInteger(seconds) || seconds < MIN_VIDEO_SECONDS || seconds > MAX_VIDEO_SECONDS) {
    throw new Error("seconds must be an integer between " + MIN_VIDEO_SECONDS + " and " + MAX_VIDEO_SECONDS);
  }
  return seconds;
}

// 统计有效生成图片数量：取带 url 与带 b64_json 条目数的较大值，避免重复计费或空结果误计费。
function imagePayloadCount(data) {
  const result = parseMaybeObject(data) || {};
  const object = plainObject(result.data);
  if (object) return trimmed(object.url) || trimmed(object.b64_json) ? 1 : 0;
  if (Array.isArray(result.data)) {
    let urls = 0;
    let encoded = 0;
    for (const entry of result.data) {
      const item = plainObject(entry) || {};
      if (trimmed(item.url)) urls++;
      if (trimmed(item.b64_json)) encoded++;
    }
    if (urls > 0 || encoded > 0) return Math.max(urls, encoded);
  }
  const fallbackUrl = trimmed(result.url) || trimmed((plainObject(result.result) || {}).url);
  return fallbackUrl ? 1 : 0;
}

// 将相对媒体路径（如 /v1/media/xxx.webp）补全为绝对 URL。
function resolveMediaURL(baseUrl, url) {
  const clean = trimmed(url);
  if (!clean) return "";
  if (clean.startsWith("/") && trimmed(baseUrl)) {
    return joinURL(baseUrl, clean);
  }
  return clean;
}

// 提取图片的绝对下载地址：优先基于 result.filename 拼接到渠道主机，保证与当前渠道连通。
function imageURL(baseUrl, data) {
  const task = parseMaybeObject(data) || {};
  const result = plainObject(task.result) || {};
  const cleanBase = trimmed(baseUrl).replace(/\/+$/, "");
  if (trimmed(result.filename) && cleanBase) {
    return cleanBase + "/v1/media/" + encodeURIComponent(trimmed(result.filename));
  }
  if (Array.isArray(task.data)) {
    for (const entry of task.data) {
      const item = plainObject(entry) || {};
      if (trimmed(item.url)) return resolveMediaURL(cleanBase, item.url);
    }
  } else if (plainObject(task.data) && trimmed(task.data.url)) {
    return resolveMediaURL(cleanBase, task.data.url);
  }
  const url = trimmed(task.url) || trimmed(result.url);
  return resolveMediaURL(cleanBase, url);
}

// 提取视频的绝对下载地址：muse2api 的 /v1/media/<文件名> 无需鉴权，优先用文件名拼接到渠道主机。
function videoURL(baseUrl, data) {
  const task = parseMaybeObject(data) || {};
  const result = plainObject(task.result) || {};
  const cleanBase = trimmed(baseUrl).replace(/\/+$/, "");
  if (trimmed(result.filename)) return cleanBase + "/v1/media/" + encodeURIComponent(trimmed(result.filename));
  const url = trimmed(task.url) || trimmed((plainObject(task.video) || {}).url) || trimmed(result.url);
  return resolveMediaURL(cleanBase, url);
}

// 构造向上游 muse2api 提交任务的请求：
// 图片走异步任务接口 /v1/images/tasks（附带 Idempotency-Key 防重试重复下单），视频走 /v1/videos。
export function buildSubmitRequest(ctx) {
  const body = Object.assign({}, ctx.requestBody || {}, { model: ctx.upstreamModel || ctx.model });
  const headers = { Authorization: "Bearer " + ctx.apiKey, "Content-Type": "application/json" };
  if (isImageContext(ctx)) {
    if (ctx.publicTaskId) headers["Idempotency-Key"] = ctx.publicTaskId;
    return { url: joinURL(ctx.baseUrl, "/v1/images/tasks"), method: "POST", headers: headers, body: body };
  }
  return { url: joinURL(ctx.baseUrl, "/v1/videos"), method: "POST", headers: headers, body: body };
}

// 解析上游提交响应，提取任务 ID；图片任务自动写入 "img__" 前缀标记，确保后续轮询始终命中图片接口。
export function parseSubmitResponse(ctx, resp) {
  const body = parseMaybeObject(resp && resp.body) || {};
  const rawTaskId = trimmed(body.id) || trimmed(body.task_id);
  if (!rawTaskId) throw new Error("muse2api did not return a task id");
  const isImage =
    trimmed(body.object) === "image.task" ||
    trimmed(body.kind) === "image" ||
    isImageContext(ctx, body);
  const storedTaskId = isImage && !rawTaskId.startsWith(IMAGE_TASK_PREFIX) ? IMAGE_TASK_PREFIX + rawTaskId : rawTaskId;
  return {
    taskId: storedTaskId,
    taskData: body,
    state: { kind: isImage ? "image" : "video", baseUrl: trimmed(ctx && ctx.baseUrl) },
  };
}

// 提交阶段提取预扣用量：图片按张数（image_count），视频同时上报时长（seconds）与次数（requests）。
export function extractUsage(ctx) {
  if (isImageContext(ctx)) return { image_count: 1 };
  return { seconds: videoSeconds(ctx.requestBody || {}), requests: 1 };
}

// 完工阶段按实际产出的图片张数结算最终用量。
export function extractUsageOnComplete(task, result, data) {
  if (!isImageContext(task, data)) return null;
  const count = imagePayloadCount(data);
  return count > 0 ? { image_count: count } : null;
}

// 构造向上游查询任务状态的请求，自动剥离内部 "img__" 前缀并路由到对应查询端点。
export function buildQueryRequest(ctx) {
  const isImage = isImageContext(ctx);
  const upstreamId = stripImageTaskPrefix(ctx.taskId);
  const path = isImage ? "/v1/images/tasks/" : "/v1/videos/";
  return {
    url: joinURL(ctx.baseUrl, path + encodeURIComponent(upstreamId)),
    method: "GET",
    headers: { Authorization: "Bearer " + ctx.apiKey },
  };
}

// 将 muse2api 返回的任务状态标准化为 New API 任务状态，并在完成时附带绝对媒体地址。
export function parseTaskResult(ctx, body) {
  const data = parseMaybeObject(body) || {};
  const statuses = {
    queued: "QUEUED",
    processing: "IN_PROGRESS",
    completed: "SUCCESS",
    succeeded: "SUCCESS",
    success: "SUCCESS",
    done: "SUCCESS",
    failed: "FAILURE",
  };
  const raw = trimmed(data.status).toLowerCase();
  const status = statuses[raw];
  if (!status) return { status: "UNKNOWN", reason: "unrecognized muse2api status: " + raw };
  if (status === "FAILURE") return { status: status, reason: trimmed(data.error) || "Muse generation failed" };
  if (status === "SUCCESS") {
    if (isImageContext(ctx, data)) {
      if (!imagePayloadCount(data)) return { status: "FAILURE", reason: "muse2api returned no image" };
      const resolvedImageUrl = imageURL(ctx.baseUrl, data);
      const out = { status: status, progress: "100%" };
      if (resolvedImageUrl) {
        out.url = resolvedImageUrl;
        out.remoteUrl = resolvedImageUrl;
      }
      return out;
    }
    const resolvedVideoUrl = videoURL(ctx.baseUrl, data);
    if (!resolvedVideoUrl) return { status: "FAILURE", reason: "muse2api returned no video" };
    return { status: status, progress: "100%", url: resolvedVideoUrl, remoteUrl: resolvedVideoUrl };
  }
  const result = { status: status };
  const progress = Number(data.progress);
  if (Number.isFinite(progress) && progress >= 0 && progress < 100) result.progress = Math.round(progress) + "%";
  return result;
}

// 向 New API 声明任务产出的可查看制品（图片或视频），支持在任务日志中直接预览/下载。
export function listArtifacts(task) {
  if (task.status !== "SUCCESS") return [];
  if (isImageContext(task)) return [{ key: "image", type: "image" }];
  return [{ key: "video", type: "video" }];
}

// 构造 New API 代理下载制品内容（/content 及任务日志预览）时的上游请求。
export function buildContentRequest(ctx) {
  if (ctx.artifactKey === "image") {
    const url = imageURL(ctx.baseUrl, ctx.data);
    if (!url) throw new Error("artifact_not_found");
    return { url: url, method: ctx.clientRequest.method, credentialless: true };
  }
  if (ctx.artifactKey === "video") {
    const url = videoURL(ctx.baseUrl, ctx.data);
    if (!url) throw new Error("artifact_not_found");
    return { url: url, method: ctx.clientRequest.method, credentialless: true };
  }
  throw new Error("artifact_not_found");
}

export const protocols = {
  openai_image: {
    decodeRequest: function (ctx) {
      const parsed = requestFields(ctx.body, ["images", "videos", "audios", "files"]);
      const req = parsed.req;
      if (req.stream !== undefined && req.stream !== false && req.stream !== "false") throw new Error("stream is not supported");
      const prompt = trimmed(req.prompt);
      if (!prompt) throw new Error("prompt is required");
      if (req.n !== undefined && req.n !== null && Number(req.n) !== 1) throw new Error("muse-image generates one image per request; n must be 1");
      if (req.response_format !== undefined && req.response_format !== "url" && req.response_format !== "b64_json") {
        throw new Error("response_format must be url or b64_json");
      }
      const collected = references(req, parsed.files);
      if (ctx.operation === "edit" && !collected.total) throw new Error("image is required");
      // 不向上游透传 response_format=b64_json：保持轮询响应体轻量（仅返回 URL），
      // 若客户端需要 b64_json，由 New API 宿主在服务端下载图片并转码返回。
      const requestBody = { model: ctx.model, prompt: prompt };
      copyStrings(requestBody, req, ["size", "aspect_ratio"]);
      applyReferences(requestBody, collected.refs);
      return { kind: "submit", model: ctx.model, action: collected.total ? "edit" : "generate", requestBody: requestBody };
    },
    // 宿主会自动补齐 created 字段，并在客户端请求 response_format=b64_json 时自动从 url 拉图转码。
    render: function (ctx, task) {
      const result = parseMaybeObject(task && task.data) || {};
      const st = parseMaybeObject(task && task.state) || {};
      const taskUrl = trimmed(task && (task.url || task.remoteUrl || task.resultUrl));
      const baseUrl =
        trimmed(ctx && ctx.baseUrl) ||
        trimmed(task && task.baseUrl) ||
        trimmed(st.baseUrl) ||
        originOf(taskUrl);
      const entries = Array.isArray(result.data) ? result.data : plainObject(result.data) ? [result.data] : [];
      const data = [];
      for (const entry of entries) {
        const item = plainObject(entry) || {};
        const image = {};
        if (trimmed(item.b64_json)) image.b64_json = trimmed(item.b64_json);
        let url = resolveMediaURL(baseUrl, item.url);
        if ((!url || url.startsWith("/")) && taskUrl && !taskUrl.startsWith("/")) url = taskUrl;
        if (url) image.url = url;
        if (!image.url && !image.b64_json) continue;
        if (trimmed(item.revised_prompt)) image.revised_prompt = trimmed(item.revised_prompt);
        data.push(image);
      }
      if (!data.length) {
        let fallbackUrl = resolveMediaURL(baseUrl, trimmed(result.url) || trimmed((plainObject(result.result) || {}).url));
        if ((!fallbackUrl || fallbackUrl.startsWith("/")) && taskUrl) fallbackUrl = taskUrl;
        if (fallbackUrl) data.push({ url: fallbackUrl });
      }
      return { data: data };
    },
  },
  openai_video: {
    decodeRequest: function (ctx) {
      const parsed = requestFields(ctx.body, ["images", "videos", "audios", "files"]);
      const req = parsed.req;
      const prompt = trimmed(req.prompt);
      if (!prompt) throw new Error("prompt is required");
      const collected = references(req, parsed.files);
      const requestBody = { model: ctx.model, prompt: prompt, duration: videoSeconds(req) };
      copyStrings(requestBody, req, ["size", "aspect_ratio", "resolution", "video_mode"]);
      applyReferences(requestBody, collected.refs);
      return { kind: "submit", model: ctx.model, action: collected.total ? "image_to_video" : "text_to_video", requestBody: requestBody };
    },
    // 宿主会自动管理 id、object、model、status、progress 与时间戳字段。
    render: function (ctx, task) {
      const output = { object: "video" };
      if (task.status === "FAILURE") output.error = { code: "video_generation_failed", message: task.fail_reason || "Muse generation failed" };
      return output;
    },
  },
};
