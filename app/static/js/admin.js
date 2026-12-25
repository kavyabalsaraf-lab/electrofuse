/* Electrofuse Admin Portal JS: confirmation dialogs & drag-drop XHR uploader */
document.addEventListener("DOMContentLoaded", () => {
  // Confirmation dialogs on destructive forms
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (evt) => {
      const msg = form.getAttribute("data-confirm") || "Are you sure?";
      if (!window.confirm(msg)) {
        evt.preventDefault();
      }
    });
  });

  // Visual File Manager drag-and-drop uploader with progress, cancel, and retry
  const dropzone = document.getElementById("fmDropzone");
  const fileInput = document.getElementById("fmFileInput");
  const uploadForm = document.getElementById("fmUploadForm");
  const queueBox = document.getElementById("fmUploadQueue");
  const progressWrap = document.getElementById("fmProgressWrap");
  const progressFill = document.getElementById("fmProgressFill");
  const progressText = document.getElementById("fmProgressText");
  const cancelBtn = document.getElementById("fmCancelUpload");
  const retryBtn = document.getElementById("fmRetryUpload");

  if (!dropzone || !fileInput || !uploadForm) return;

  let activeXhr = null;
  let lastFiles = null;

  function setStatus(text) {
    if (progressText) progressText.textContent = text;
  }

  function uploadFiles(fileList) {
    if (!fileList || !fileList.length) return;
    lastFiles = fileList;

    const formData = new FormData(uploadForm);
    // Replace input files with dropped/selected FileList
    formData.delete("files");
    Array.from(fileList).forEach((f) => formData.append("files", f));

    if (queueBox) {
      queueBox.textContent = `Selected: ${Array.from(fileList).map((f) => f.name).join(", ")}`;
    }
    if (progressWrap) progressWrap.style.display = "flex";
    if (progressFill) progressFill.style.width = "0%";
    if (cancelBtn) cancelBtn.style.display = "inline-flex";
    if (retryBtn) retryBtn.style.display = "none";
    setStatus("Uploading 0%...");

    const xhr = new XMLHttpRequest();
    activeXhr = xhr;
    xhr.open("POST", uploadForm.action, true);
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
    xhr.setRequestHeader("Accept", "application/json");

    xhr.upload.addEventListener("progress", (e) => {
      if (e.lengthComputable) {
        const pct = Math.round((e.loaded / e.total) * 100);
        if (progressFill) progressFill.style.width = `${pct}%`;
        setStatus(`Uploading ${pct}%...`);
      }
    });

    xhr.addEventListener("load", () => {
      activeXhr = null;
      if (cancelBtn) cancelBtn.style.display = "none";
      let payload = {};
      try {
        payload = JSON.parse(xhr.responseText || "{}");
      } catch (_err) {
        payload = { ok: false, errors: ["Unexpected server response."] };
      }

      if (payload.ok) {
        const count = (payload.uploaded || []).length;
        window.showToast(`Uploaded ${count} file(s) securely.`, "success");
        if (payload.errors && payload.errors.length) {
          payload.errors.forEach((err) => window.showToast(err, "warning", 6000));
          setStatus(`Uploaded ${count} file(s) with ${payload.errors.length} warning(s). Refreshing...`);
        } else {
          setStatus(`Completed! Refreshing folder...`);
        }
        window.setTimeout(() => window.location.reload(), 800);
      } else {
        const errs = payload.errors || [payload.error || "Upload failed."];
        errs.forEach((err) => window.showToast(err, "error", 6000));
        setStatus(`Upload failed: ${errs[0]}`);
        if (retryBtn) retryBtn.style.display = "inline-flex";
      }
    });

    xhr.addEventListener("error", () => {
      activeXhr = null;
      if (cancelBtn) cancelBtn.style.display = "none";
      if (retryBtn) retryBtn.style.display = "inline-flex";
      setStatus("Network error during upload.");
      window.showToast("Network error during upload.", "error");
    });

    xhr.addEventListener("abort", () => {
      activeXhr = null;
      if (cancelBtn) cancelBtn.style.display = "none";
      if (retryBtn) retryBtn.style.display = "inline-flex";
      setStatus("Upload canceled.");
      window.showToast("Upload canceled.", "warning");
    });

    xhr.send(formData);
  }

  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });

  ["dragenter", "dragover"].forEach((evtName) => {
    dropzone.addEventListener(evtName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.add("dragover");
    });
  });

  ["dragleave", "drop"].forEach((evtName) => {
    dropzone.addEventListener(evtName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.remove("dragover");
    });
  });

  dropzone.addEventListener("drop", (e) => {
    if (e.dataTransfer && e.dataTransfer.files.length) {
      uploadFiles(e.dataTransfer.files);
    }
  });

  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files.length) {
      uploadFiles(fileInput.files);
    }
  });

  if (cancelBtn) {
    cancelBtn.addEventListener("click", () => {
      if (activeXhr) activeXhr.abort();
    });
  }

  if (retryBtn) {
    retryBtn.addEventListener("click", () => {
      if (lastFiles) uploadFiles(lastFiles);
    });
  }
});

