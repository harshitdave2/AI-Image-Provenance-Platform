/**
 * app.js — AI Provenance Platform
 * Client-side interactivity: uploads, verification, UI state, toasts.
 */

"use strict";

// ── Toast Notifications ──────────────────────────────────────────────────────

const Toaster = {
  _container: null,

  _getContainer() {
    if (!this._container) {
      this._container = document.createElement("div");
      this._container.className = "toast-container";
      document.body.appendChild(this._container);
    }
    return this._container;
  },

  show(message, type = "info", duration = 4000) {
    const icons = {
      success: `<svg viewBox="0 0 20 20" fill="currentColor" width="16" height="16" style="color:#10b981"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z" clip-rule="evenodd"/></svg>`,
      error:   `<svg viewBox="0 0 20 20" fill="currentColor" width="16" height="16" style="color:#ef4444"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zM8.707 7.293a1 1 0 00-1.414 1.414L8.586 10l-1.293 1.293a1 1 0 101.414 1.414L10 11.414l1.293 1.293a1 1 0 001.414-1.414L11.414 10l1.293-1.293a1 1 0 00-1.414-1.414L10 8.586 8.707 7.293z" clip-rule="evenodd"/></svg>`,
      info:    `<svg viewBox="0 0 20 20" fill="currentColor" width="16" height="16" style="color:#6366f1"><path fill-rule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7-4a1 1 0 11-2 0 1 1 0 012 0zM9 9a1 1 0 000 2v3a1 1 0 001 1h1a1 1 0 100-2v-3a1 1 0 00-1-1H9z" clip-rule="evenodd"/></svg>`,
    };

    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;
    toast.innerHTML = `${icons[type] || icons.info}<span>${message}</span>`;
    this._getContainer().appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transition = "opacity 0.3s";
      setTimeout(() => toast.remove(), 300);
    }, duration);
  },
};

window.toast = Toaster;


// ── Drag & Drop Upload Zone ──────────────────────────────────────────────────

function initDropZone(zoneId, inputId, previewId) {
  const zone    = document.getElementById(zoneId);
  const input   = document.getElementById(inputId);
  const preview = previewId ? document.getElementById(previewId) : null;

  if (!zone || !input) return;

  const highlight   = () => zone.classList.add("drag-over");
  const unhighlight = () => zone.classList.remove("drag-over");

  zone.addEventListener("dragenter",  e => { e.preventDefault(); highlight(); });
  zone.addEventListener("dragleave",  unhighlight);
  zone.addEventListener("dragover",   e => { e.preventDefault(); highlight(); });
  zone.addEventListener("drop", e => {
    e.preventDefault();
    unhighlight();
    const files = e.dataTransfer.files;
    if (files.length > 0) {
      input.files = files;
      handleFileSelected(files[0], preview);
    }
  });

  input.addEventListener("change", e => {
    if (e.target.files.length > 0) {
      handleFileSelected(e.target.files[0], preview);
    }
  });
}

function handleFileSelected(file, previewEl) {
  if (!file || !previewEl) return;

  if (!file.type.startsWith("image/")) {
    Toaster.show("Please select a valid image file.", "error");
    return;
  }

  const reader = new FileReader();
  reader.onload = e => {
    previewEl.innerHTML = `
      <img src="${e.target.result}"
           alt="Preview"
           style="max-width:100%;max-height:280px;border-radius:10px;object-fit:contain;">
      <p style="margin-top:10px;font-size:0.8125rem;color:var(--text-muted);">
        ${file.name} &nbsp;·&nbsp; ${(file.size / 1024).toFixed(1)} KB
      </p>`;
    previewEl.style.display = "block";
  };
  reader.readAsDataURL(file);
}


// ── Certify Upload Form ──────────────────────────────────────────────────────

function initUploadForm() {
  const form    = document.getElementById("certify-form");
  const btn     = document.getElementById("certify-btn");
  const result  = document.getElementById("certify-result");
  if (!form) return;

  form.addEventListener("submit", async e => {
    e.preventDefault();

    const input = document.getElementById("image-input");
    if (!input || !input.files.length) {
      Toaster.show("Please select an image first.", "error"); return;
    }

    // Show loading state
    btn.disabled = true;
    btn.innerHTML = `<div class="spinner"></div> Certifying…`;

    const fd = new FormData(form);

    try {
      const resp = await fetch("/api/upload", { method: "POST", body: fd });
      const data = await resp.json();

      if (data.success) {
        renderCertifySuccess(result, data);
        Toaster.show("Image certified successfully!", "success");
      } else {
        renderCertifyError(result, data.error || "Certification failed.");
        Toaster.show(data.error || "Certification failed.", "error");
      }
    } catch (err) {
      renderCertifyError(result, "Network error — please try again.");
      Toaster.show("Network error.", "error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="16" height="16"><polyline points="20 6 9 17 4 12"/></svg> Certify Image`;
    }
  });
}

function renderCertifySuccess(container, data) {
  if (!container) return;
  container.innerHTML = `
    <div class="alert alert-success">
      <svg viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z" clip-rule="evenodd"/></svg>
      <div>
        <strong>Certification successful!</strong>
        <div style="margin-top:10px;font-size:0.8125rem;display:flex;flex-direction:column;gap:6px;">
          <div>UUID: <span class="uuid-chip">${data.uuid}</span></div>
          <div>Creator: <strong style="color:var(--text-primary)">${data.creator}</strong></div>
          <div>Certified: ${new Date(data.timestamp).toLocaleString()}</div>
          <div>Quality: ${data.embed_info?.psnr_db?.toFixed(1)} dB PSNR &nbsp;·&nbsp; ${data.embed_info?.capacity_pct?.toFixed(1)}% capacity used</div>
        </div>
        <div style="margin-top:14px;display:flex;gap:10px;flex-wrap:wrap;">
          <a href="${data.download_url}" class="btn btn-primary btn-sm">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="14" height="14"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
            Download Certified Image
          </a>
          <a href="/manifest/${data.uuid}" class="btn btn-ghost btn-sm">View Manifest</a>
        </div>
      </div>
    </div>`;
  container.style.display = "block";
  container.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function renderCertifyError(container, message) {
  if (!container) return;
  container.innerHTML = `
    <div class="alert alert-error">
      <svg viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zM8.707 7.293a1 1 0 00-1.414 1.414L8.586 10l-1.293 1.293a1 1 0 101.414 1.414L10 11.414l1.293 1.293a1 1 0 001.414-1.414L11.414 10l1.293-1.293a1 1 0 00-1.414-1.414L10 8.586 8.707 7.293z" clip-rule="evenodd"/></svg>
      <div><strong>Certification failed</strong><br>${message}</div>
    </div>`;
  container.style.display = "block";
}


// ── Generate Form ────────────────────────────────────────────────────────────

function initGenerateForm() {
  const form = document.getElementById("generate-form");
  const btn  = document.getElementById("generate-btn");
  const res  = document.getElementById("generate-result");
  if (!form) return;

  form.addEventListener("submit", async e => {
    e.preventDefault();
    const prompt = document.getElementById("prompt-input")?.value?.trim();
    if (!prompt) { Toaster.show("Please enter a prompt.", "error"); return; }

    btn.disabled = true;
    btn.innerHTML = `<div class="spinner"></div> Generating & Certifying…`;

    try {
      const resp = await fetch("/api/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt }),
      });
      const data = await resp.json();

      if (data.success) {
        renderCertifySuccess(res, data);
        Toaster.show(`Image generated via ${data.generation_backend} and certified!`, "success");
      } else {
        renderCertifyError(res, data.error || "Generation failed.");
        Toaster.show(data.error || "Generation failed.", "error");
      }
    } catch (err) {
      renderCertifyError(res, "Network error.");
      Toaster.show("Network error.", "error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="16" height="16"><path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/></svg> Generate & Certify`;
    }
  });
}


// ── Verify Form ──────────────────────────────────────────────────────────────

function initVerifyForm() {
  const form = document.getElementById("verify-form");
  const btn  = document.getElementById("verify-btn");
  const res  = document.getElementById("verify-result");
  if (!form) return;

  form.addEventListener("submit", async e => {
    e.preventDefault();

    const input = document.getElementById("verify-input");
    if (!input || !input.files.length) {
      Toaster.show("Please select an image to verify.", "error"); return;
    }

    btn.disabled = true;
    btn.innerHTML = `<div class="spinner"></div> Verifying…`;
    if (res) res.style.display = "none";

    const fd = new FormData();
    fd.append("image", input.files[0]);

    try {
      const resp = await fetch("/api/verify", { method: "POST", body: fd });
      const data = await resp.json();
      renderVerifyResult(res, data);
    } catch (err) {
      Toaster.show("Network error during verification.", "error");
    } finally {
      btn.disabled = false;
      btn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="16" height="16"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg> Verify Provenance`;
    }
  });
}

const STATUS_COLORS = {
  AUTHENTIC:          "var(--authentic)",
  PARTIALLY_MODIFIED: "var(--partial)",
  TAMPERED:           "var(--tampered)",
  NO_WATERMARK:       "var(--none)",
  ERROR:              "var(--tampered)",
};

function renderVerifyResult(container, data) {
  if (!container) return;

  const statusMeta = data.status_meta || {};
  const statusClass = `status-${(statusMeta.css_class || "none").replace("status-", "")}`;
  const color = STATUS_COLORS[data.status] || "var(--none)";

  const checkIcon = (ok) => ok
    ? `<div class="check-icon pass"><svg viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M16.707 5.293a1 1 0 010 1.414l-8 8a1 1 0 01-1.414 0l-4-4a1 1 0 011.414-1.414L8 12.586l7.293-7.293a1 1 0 011.414 0z" clip-rule="evenodd"/></svg></div>`
    : `<div class="check-icon fail"><svg viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M4.293 4.293a1 1 0 011.414 0L10 8.586l4.293-4.293a1 1 0 111.414 1.414L11.414 10l4.293 4.293a1 1 0 01-1.414 1.414L10 11.414l-4.293 4.293a1 1 0 01-1.414-1.414L8.586 10 4.293 5.707a1 1 0 010-1.414z" clip-rule="evenodd"/></svg></div>`;

  const qrSection = data.qr_code
    ? `<div class="qr-frame"><img src="${data.qr_code}" width="140" height="140" alt="Verification QR Code"></div>
       <p class="text-muted mt-2">Scan to verify</p>`
    : "";

  const manifestLink = data.manifest_url
    ? `<a href="${data.manifest_url.replace('/api/', '/manifest/')}" class="btn btn-ghost btn-sm">View Full Manifest</a>`
    : "";

  container.innerHTML = `
    <div class="${statusMeta.css_class || 'status-none'} status-display">
      <div class="status-icon" style="background:${color}22;margin-bottom:14px;">
        <svg viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="2" width="32" height="32">
          <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
        </svg>
      </div>
      <div class="status-label" style="color:${color}">${statusMeta.label || data.status}</div>
      <div class="status-desc">${statusMeta.description || data.reason}</div>
    </div>

    <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:20px;">
      <div class="card card-padded">
        <div class="text-xs text-muted mb-2" style="text-transform:uppercase;letter-spacing:0.08em">Confidence</div>
        <div style="font-size:1.75rem;font-weight:800;color:${color}">${data.confidence_pct}%</div>
        <div class="conf-bar-wrap mt-2">
          <div class="conf-bar-fill conf-${data.status?.toLowerCase().replace('_','-') || 'none'}"
               style="width:${data.confidence_pct}%"></div>
        </div>
        <div class="text-xs text-muted mt-2">${data.confidence_label} confidence</div>
      </div>
      <div class="card card-padded" style="text-align:center">
        ${qrSection || `<div class="text-muted" style="font-size:0.8125rem;padding-top:10px;">QR code unavailable</div>`}
      </div>
    </div>

    <div class="card">
      <div class="card-header"><h3>Cryptographic Checks</h3></div>
      <div class="card-body">
        <div class="check-row">
          ${checkIcon(data.watermark_valid)}
          <div><div class="check-label">Watermark</div>
               <div class="check-detail">${data.watermark_valid ? "DCT watermark successfully extracted" : "No valid watermark found"}</div></div>
        </div>
        <div class="check-row">
          ${checkIcon(data.signature_valid)}
          <div><div class="check-label">RSA Signature</div>
               <div class="check-detail">${data.signature_valid ? "Manifest signature verified" : "Signature invalid or manifest not found"}</div></div>
        </div>
        <div class="check-row">
          ${checkIcon(data.hash_match)}
          <div><div class="check-label">Hash Match</div>
               <div class="check-detail">${data.hash_match ? "Image hash matches certified original" : "Hash mismatch — image was modified"}</div></div>
        </div>
      </div>
    </div>

    ${data.uuid ? `
    <div class="card mt-4">
      <div class="card-header">
        <h3>Provenance Info</h3>
        ${manifestLink}
      </div>
      <div class="card-body">
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;">
          <div>
            <div class="text-xs text-muted mb-1">UUID</div>
            <div class="uuid-chip" style="font-size:0.75rem">${data.uuid}</div>
          </div>
          <div>
            <div class="text-xs text-muted mb-1">Creator</div>
            <div style="font-size:0.875rem;font-weight:600">${data.creator || 'Unknown'}</div>
          </div>
          <div>
            <div class="text-xs text-muted mb-1">Certified</div>
            <div style="font-size:0.875rem">${data.timestamp ? new Date(data.timestamp).toLocaleString() : 'N/A'}</div>
          </div>
          <div>
            <div class="text-xs text-muted mb-1">Verified At</div>
            <div style="font-size:0.875rem">${data.verified_at ? new Date(data.verified_at).toLocaleString() : 'N/A'}</div>
          </div>
        </div>
      </div>
    </div>` : ""}

    <div class="card mt-4">
      <div class="accordion-item open">
        <div class="accordion-trigger" onclick="this.closest('.accordion-item').classList.toggle('open')">
          Extraction Diagnostics
          <svg viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M5.293 7.293a1 1 0 011.414 0L10 10.586l3.293-3.293a1 1 0 111.414 1.414l-4 4a1 1 0 01-1.414 0l-4-4a1 1 0 010-1.414z" clip-rule="evenodd"/></svg>
        </div>
        <div class="accordion-body" style="padding:0 0 14px;">
          <table class="data-table">
            <tr><td>BER</td><td style="color:var(--text-primary);font-weight:600">${data.extraction?.bit_error_pct ?? 'N/A'}%</td></tr>
            <tr><td>Bits Read</td><td>${data.extraction?.raw_bits_read ?? 'N/A'}</td></tr>
            <tr><td>CRC Valid</td><td>${data.extraction?.crc_ok ? '✅ Yes' : '❌ No'}</td></tr>
            <tr><td>Magic Valid</td><td>${data.extraction?.magic_ok ? '✅ Yes' : '❌ No'}</td></tr>
          </table>
        </div>
      </div>
    </div>`;

  container.style.display = "block";
  container.scrollIntoView({ behavior: "smooth", block: "start" });
}


// ── Accordions ───────────────────────────────────────────────────────────────

function initAccordions() {
  document.querySelectorAll(".accordion-trigger").forEach(trigger => {
    trigger.addEventListener("click", () => {
      trigger.closest(".accordion-item").classList.toggle("open");
    });
  });
}


// ── Copy to Clipboard ─────────────────────────────────────────────────────────

function copyText(text, label = "Copied!") {
  navigator.clipboard.writeText(text).then(() => {
    Toaster.show(label, "success");
  }).catch(() => {
    Toaster.show("Copy failed — please copy manually.", "error");
  });
}

window.copyText = copyText;


// ── Active Nav Link ───────────────────────────────────────────────────────────

function setActiveNavLink() {
  const path = window.location.pathname;
  document.querySelectorAll(".nav-link[data-path]").forEach(link => {
    const linkPath = link.dataset.path;
    if (path === linkPath || (linkPath !== "/" && path.startsWith(linkPath))) {
      link.classList.add("active");
    }
  });
}


// ── Initialise ────────────────────────────────────────────────────────────────

document.addEventListener("DOMContentLoaded", () => {
  setActiveNavLink();
  initAccordions();

  // Upload page
  initDropZone("upload-zone", "image-input", "image-preview");
  initUploadForm();

  // Generate page
  initGenerateForm();

  // Verify page
  initDropZone("verify-zone", "verify-input", "verify-preview");
  initVerifyForm();
});
