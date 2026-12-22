import { api, queryPayload, uploadPayload } from "./api.js";

const uploadForm = document.getElementById("upload-form");
const questionForm = document.getElementById("question-form");
const answer = document.getElementById("answer");
const documentList = document.getElementById("documents");

// Use textContent so text from documents is never interpreted as HTML.
function addText(parent, tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  parent.appendChild(element);
  return element;
}

function showQuotes(parent, supports, hits) {
  for (const support of supports) {
    addText(parent, "blockquote", support.quote);
    const hit = hits.find(function (item) {
      return item.passage.passage_id === support.passage_id;
    });
    if (hit) {
      let location = hit.document.metadata.title;
      if (hit.passage.section_path.length) location += " — " + hit.passage.section_path.join(" / ");
      if (hit.passage.page) location += " — page " + hit.passage.page;
      addText(parent, "p", location + " (" + support.passage_id + ")");
    }
  }
}

function showAnswer(data) {
  answer.replaceChildren();
  const result = data.result;
  const hits = data.retrieval.hits;
  addText(answer, "h3", "Answer");
  addText(answer, "p", data.mode + " · " + result.status.replaceAll("_", " "));
  if (result.status === "answered") {
    addText(answer, "p", data.verification.evidence_strength + " evidence");
  }

  if (result.status === "not_found") addText(answer, "p", "No supporting evidence was found.");
  if (result.status === "insufficient_evidence") addText(answer, "p", "There is not enough verified evidence to answer.");
  if (result.fallback_reason === "failed_verification") {
    addText(answer, "p", "The generated answer failed its evidence checks. Review the passages below.");
  }
  for (const claim of result.claims) {
    addText(answer, "p", claim.text);
    showQuotes(answer, claim.supports, hits);
  }
  if (result.clarification) {
    addText(answer, "p", result.clarification.question);
    addText(answer, "p", "Options: " + result.clarification.options.join(", ") + ". Set the answer context and ask again.");
  }
  for (const conflict of result.conflicts) {
    addText(answer, "h4", conflict.topic);
    addText(answer, "p", conflict.resolution.replaceAll("_", " "));
    showQuotes(answer, conflict.sides, hits);
  }

  const evidence = document.createElement("details");
  addText(evidence, "summary", "Retrieved evidence");
  for (const hit of hits) {
    addText(evidence, "h4", hit.document.metadata.title);
    addText(evidence, "p", hit.applicable ? "Applicable evidence" : "Other-version comparison only");
    addText(evidence, "pre", hit.passage.text);
  }
  for (const warning of data.retrieval.warnings) addText(evidence, "p", warning);
  for (const check of data.verification.checks) {
    addText(evidence, "p", check.verdict + ": " + check.reason);
  }
  answer.appendChild(evidence);
}

async function loadDocuments() {
  documentList.textContent = "Loading documents…";
  try {
    const data = await api("sources:read", { document_id: null });
    documentList.replaceChildren();
    if (!data.documents.length) addText(documentList, "li", "No documents uploaded yet.");
    for (const doc of data.documents) {
      const item = addText(documentList, "li", "");
      const button = addText(item, "button", doc.metadata.title + " (" + doc.passage_count + " passages)");
      button.type = "button";
      button.onclick = function () { loadSource(doc.document_id); };
    }
  } catch (error) {
    documentList.replaceChildren();
    addText(documentList, "li", error.message);
  }
}

async function loadSource(id) {
  const source = document.getElementById("source");
  source.parentElement.open = true;
  source.textContent = "Loading source…";
  try {
    const data = await api("sources:read", { document_id: id });
    source.replaceChildren();
    addText(source, "h3", data.documents[0].metadata.title);
    for (const passage of data.passages) {
      addText(source, "h4", passage.section_path.join(" / ") || "Passage");
      addText(source, "p", passage.passage_id + (passage.page ? " — page " + passage.page : ""));
      addText(source, "pre", passage.text);
    }
  } catch (error) {
    source.textContent = error.message;
  }
}

async function loadStatus() {
  const status = document.getElementById("status");
  try {
    const data = await api("health", undefined, { timeout: 15000 });
    if (data.mode === "mock") {
      status.textContent = "Mock mode: every question returns the same synthetic sample. Uploads are not indexed.";
    } else {
      status.textContent = data.ready ? "Live mode: ready." : "Live mode: check Ollama and Pinecone.";
    }
  } catch (error) {
    status.textContent = error.message;
  }
}

questionForm.onsubmit = async function (event) {
  event.preventDefault();
  const ask = document.getElementById("ask");
  if (ask.disabled) return;
  ask.disabled = true;
  answer.textContent = "Searching documents and checking the answer…";
  try {
    const payload = queryPayload(document.getElementById("question").value, {
      product: document.getElementById("product").value,
      version: document.getElementById("version").value,
      environment: document.getElementById("environment").value,
    });
    showAnswer(await api("query", payload));
  } catch (error) {
    answer.textContent = error.message;
  } finally {
    ask.disabled = false;
  }
};

function readFile(file) {
  return new Promise(function (resolve, reject) {
    const reader = new FileReader();
    reader.onload = function () { resolve(reader.result.split(",")[1]); };
    reader.onerror = function () { reject(new Error("Could not read " + file.name)); };
    reader.readAsDataURL(file);
  });
}

uploadForm.onsubmit = async function (event) {
  event.preventDefault();
  const button = document.getElementById("upload");
  const status = document.getElementById("upload-status");
  if (button.disabled) return;
  button.disabled = true;
  status.textContent = "Uploading documents…";
  try {
    const metadata = {
      product: uploadForm.elements.product.value,
      version: uploadForm.elements.version.value,
      environment: uploadForm.elements.environment.value,
      family_id: uploadForm.elements.family_id.value,
    };
    const files = Array.from(document.getElementById("files").files);
    const payload = await uploadPayload(files, metadata, readFile);
    const data = await api("documents:ingest", payload);
    status.replaceChildren();
    for (const item of data.results) {
      let message = item.filename + ": " + item.state;
      if (item.error) message += " — " + item.error.code + ": " + item.error.message;
      addText(status, "span", message + " ");
    }
    await loadDocuments();
    await loadStatus();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

document.getElementById("refresh").onclick = loadDocuments;
await loadStatus();
await loadDocuments();
