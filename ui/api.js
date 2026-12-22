// Small helpers shared by the page and its tests.
export const MAX_FILE_BYTES = 10 * 1024 * 1024;
export const MAX_BATCH_BYTES = 50 * 1024 * 1024;

export function queryPayload(question, context = {}) {
  const text = question.trim();
  if (!text || [...text].length > 2000) {
    throw new Error("Enter a question containing 1–2,000 characters.");
  }
  return {
    question: text,
    context: {
      product: context.product?.trim() || null,
      version: context.version?.trim() || null,
      environment: context.environment?.trim() || null,
    },
  };
}

export async function api(route, body, options = {}) {
  const fetcher = options.fetcher || fetch;
  const request = {
    method: "GET",
    signal: AbortSignal.timeout(options.timeout || 600000),
  };
  if (body !== undefined) {
    request.method = "POST";
    request.headers = { "Content-Type": "application/json" };
    request.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetcher("/v1/" + route, request);
  } catch (error) {
    if (error.name === "TimeoutError" || error.name === "AbortError") {
      throw new Error("The request timed out. Check the backend before submitting again.");
    }
    throw new Error("Cannot reach the backend. Check that FastAPI is running.");
  }

  let result;
  try {
    result = await response.json();
  } catch {
    throw new Error("The backend returned an unreadable response.");
  }
  if (result?.ok === false && result.data === null && result.error?.code && result.error?.message) {
    throw new Error(result.error.code + ": " + result.error.message + " (Request: " + result.request_id + ")");
  }
  if (!response.ok || result?.ok !== true || !result.data || result.error !== null) {
    throw new Error("The backend returned an invalid response.");
  }
  return result.data;
}

export function validateFiles(files) {
  if (files.length < 1 || files.length > 20) {
    throw new Error("Choose between 1 and 20 documents.");
  }
  let total = 0;
  for (const file of files) {
    if (file.size > MAX_FILE_BYTES) throw new Error("Each file must be at most 10 MiB.");
    if (!/\.(pdf|html?|md|markdown|txt)$/i.test(file.name)) {
      throw new Error("Use PDF, HTML, Markdown, or TXT files.");
    }
    total += file.size;
  }
  if (total > MAX_BATCH_BYTES) throw new Error("The batch must be at most 50 MiB.");
}

export async function uploadPayload(files, metadata, encode) {
  validateFiles(files);
  const documents = [];
  for (const file of files) {
    documents.push({
      filename: file.name,
      content_base64: await encode(file),
      metadata: {
        title: file.name,
        source_url: null,
        product: metadata.product?.trim() || null,
        version: metadata.version?.trim() || null,
        environment: metadata.environment?.trim() || null,
        family_id: metadata.family_id?.trim() || null,
        published_at: null,
        origin: "user",
      },
    });
  }
  return { documents };
}
