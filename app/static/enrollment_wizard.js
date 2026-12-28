(function () {
  var root = document.getElementById("enrollment-wizard-root");
  if (!root) return;

  var csrf = root.getAttribute("data-csrf") || "";
  var modal = document.getElementById("wizard-modal");
  var btnOpen = document.getElementById("btn-open-wizard");
  var btnClose = document.getElementById("btn-close-wizard");
  var btnCancelPrep = document.getElementById("btn-cancel-prep");
  var btnCancelWizard = document.getElementById("btn-cancel-wizard");
  var feedback = document.getElementById("wizard-feedback");

  var step1 = document.getElementById("wizard-step-1");
  var step2 = document.getElementById("wizard-step-2");
  var step3 = document.getElementById("wizard-step-3");
  var step4 = document.getElementById("wizard-step-4");
  var pill1 = document.getElementById("pill-step-1");
  var pill2 = document.getElementById("pill-step-2");
  var pill3 = document.getElementById("pill-step-3");

  var formEmp = document.getElementById("wizard-employee-form");
  var btnStartCam = document.getElementById("btn-start-capture");
  var btnCapture = document.getElementById("btn-capture-pose");
  var btnRetake = document.getElementById("btn-retake-pose");
  var btnNextPose = document.getElementById("btn-next-pose");
  var btnCommit = document.getElementById("btn-commit-wizard");
  var btnDoneClose = document.getElementById("btn-done-close");

  var previewPrep = document.getElementById("camera-preview-prep");
  var previewCapture = document.getElementById("camera-preview-capture");
  var resultImg = document.getElementById("capture-result-img");
  var ovalCapture = document.getElementById("guide-oval-capture");
  var countdownEl = document.getElementById("camera-countdown");
  var metricsBar = document.getElementById("capture-metrics-bar");
  var metricConf = document.getElementById("metric-yolo-conf");
  var metricSim = document.getElementById("metric-arcface-sim");
  var metricSharp = document.getElementById("metric-sharpness");

  var poseLabel = document.getElementById("current-pose-label");
  var selectedNameEl = document.getElementById("wizard-selected-name");
  var doneSummaryEl = document.getElementById("wizard-done-summary");

  var poses = [
    { key: "front", label: "1/5 Hadap Depan" },
    { key: "left", label: "2/5 Tengok Kiri" },
    { key: "right", label: "3/5 Tengok Kanan" },
    { key: "up", label: "4/5 Dongak Atas" },
    { key: "down", label: "5/5 Tunduk Bawah" }
  ];

  var employeeId = null;
  var employeeName = "";
  var poseIndex = 0;
  var captured = {};
  var previewTimer = null;
  var countdownTimer = null;
  var activePreviewImg = null;

  function setFeedback(msg, kind) {
    if (!msg) {
      feedback.hidden = true;
      feedback.textContent = "";
      return;
    }
    feedback.hidden = false;
    feedback.className = "flash flash-" + (kind === "success" ? "success" : "error");
    feedback.textContent = msg;
  }

  function clearCountdown() {
    if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
    countdownEl.hidden = true;
  }

  function stopPreview() {
    if (previewTimer) {
      clearInterval(previewTimer);
      previewTimer = null;
    }
    activePreviewImg = null;
  }

  function startPreview(imgEl) {
    stopPreview();
    activePreviewImg = imgEl;
    function tick() {
      if (!activePreviewImg || modal.hidden) return;
      activePreviewImg.src = "/enrollment/preview.jpg?t=" + Date.now();
    }
    tick();
    previewTimer = setInterval(tick, 300);
  }

  function showLiveMode() {
    clearCountdown();
    previewCapture.hidden = false;
    ovalCapture.hidden = false;
    resultImg.hidden = true;
    metricsBar.hidden = true;
    btnCapture.hidden = false;
    btnCapture.disabled = false;
    btnRetake.hidden = true;
    btnNextPose.hidden = true;
    btnCommit.hidden = true;
    startPreview(previewCapture);
  }

  function showReviewMode(data) {
    stopPreview();
    clearCountdown();
    previewCapture.hidden = true;
    ovalCapture.hidden = true;
    resultImg.src = data.preview_data_url || "";
    resultImg.hidden = false;
    metricConf.textContent = data.det_confidence !== null ? data.det_confidence + "%" : "-";
    metricSim.textContent = data.similarity_vs_front !== null
      ? (data.similarity_vs_front * 100).toFixed(1) + "%"
      : "-";
    metricSharp.textContent = data.sharpness !== null ? data.sharpness : "-";
    metricsBar.hidden = false;

    btnCapture.hidden = true;
    btnRetake.hidden = false;
    var isLast = poseIndex >= poses.length - 1;
    btnNextPose.hidden = isLast;
    // Tombol Selesai hanya tampil setelah kelima pose benar-benar lengkap.
    var allFive = Object.keys(captured).length >= poses.length;
    btnCommit.hidden = !(isLast && allFive);
    btnCommit.disabled = !allFive;
  }

  function renderDots() {
    poseLabel.textContent = poses[poseIndex].label;
    for (var i = 0; i < poses.length; i++) {
      var dot = document.getElementById("pose-dot-" + i);
      if (!dot) continue;
      if (captured[poses[i].key]) {
        dot.className = "pose-dot done";
      } else if (i === poseIndex) {
        dot.className = "pose-dot active";
      } else {
        dot.className = "pose-dot";
      }
    }
  }

  function showStep(n) {
    clearCountdown();
    step1.hidden = n !== 1;
    step2.hidden = n !== 2;
    step3.hidden = n !== 3;
    step4.hidden = n !== 4;
    pill1.className = "wizard-step-pill" + (n === 1 ? " active" : n > 1 ? " done" : "");
    pill2.className = "wizard-step-pill" + (n === 2 ? " active" : n > 2 ? " done" : "");
    pill3.className = "wizard-step-pill" + (n === 3 ? " active" : n > 3 ? " done" : "");
    if (n === 2) {
      startPreview(previewPrep);
    } else if (n === 3) {
      renderDots();
      showLiveMode();
    } else {
      stopPreview();
    }
  }

  function openWizard(existingId, existingName) {
    setFeedback("", "success");
    captured = {};
    poseIndex = 0;
    modal.hidden = false;
    if (existingId) {
      employeeId = existingId;
      employeeName = existingName || ("ID " + existingId);
      selectedNameEl.textContent = employeeName;
      showStep(2);
    } else {
      employeeId = null;
      employeeName = "";
      formEmp.reset();
      showStep(1);
    }
  }

  function closeWizard() {
    clearCountdown();
    stopPreview();
    modal.hidden = true;
  }

  function doCapture() {
    if (!employeeId) return;
    var p = poses[poseIndex];
    btnCapture.disabled = true;
    setFeedback("", "success");

    var fd = new FormData();
    fd.append("csrf_token", csrf);
    fd.append("employee_id", String(employeeId));
    fd.append("pose", p.key);

    fetch("/enrollment/wizard/capture", { method: "POST", body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) {
          setFeedback(data.message || "Gagal mengambil foto.", "error");
          btnCapture.disabled = false;
          return;
        }
        captured[p.key] = true;
        renderDots();
        showReviewMode(data);
      })
      .catch(function () {
        setFeedback("Gagal menghubungi server.", "error");
        btnCapture.disabled = false;
      });
  }

  if (btnOpen) btnOpen.addEventListener("click", function () { openWizard(null, ""); });
  if (btnClose) btnClose.addEventListener("click", closeWizard);
  if (btnCancelPrep) btnCancelPrep.addEventListener("click", closeWizard);
  if (btnCancelWizard) btnCancelWizard.addEventListener("click", closeWizard);
  if (btnDoneClose) btnDoneClose.addEventListener("click", function () {
    closeWizard();
    window.location.reload();
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !modal.hidden) closeWizard();
  });

  document.querySelectorAll("[data-enroll-emp-id]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var id = parseInt(btn.getAttribute("data-enroll-emp-id"), 10);
      var name = btn.getAttribute("data-enroll-emp-name") || "";
      var fd = new FormData();
      fd.append("csrf_token", csrf);
      fd.append("employee_id", String(id));
      fetch("/enrollment/wizard/create-employee", { method: "POST", body: fd, credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (data.ok) {
            openWizard(data.id, data.code + " - " + data.name);
          } else {
            openWizard(id, name);
            setFeedback(data.message || "Gagal menyiapkan sesi.", "error");
          }
        })
        .catch(function () { openWizard(id, name); });
    });
  });

  formEmp.addEventListener("submit", function (event) {
    event.preventDefault();
    setFeedback("", "success");
    var fd = new FormData(formEmp);
    fd.append("csrf_token", csrf);
    fetch("/enrollment/wizard/create-employee", { method: "POST", body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) {
          setFeedback(data.message || "Gagal menyimpan karyawan.", "error");
          return;
        }
        employeeId = data.id;
        employeeName = data.code + " - " + data.name;
        selectedNameEl.textContent = employeeName;
        showStep(2);
      })
      .catch(function () {
        setFeedback("Koneksi ke server gagal.", "error");
      });
  });

  btnStartCam.addEventListener("click", function () {
    setFeedback("", "success");
    poseIndex = 0;
    showStep(3);
  });

  btnCapture.addEventListener("click", function () {
    if (countdownTimer || !employeeId) return;
    setFeedback("", "success");
    btnCapture.disabled = true;
    var left = 3;
    countdownEl.textContent = String(left);
    countdownEl.hidden = false;
    countdownTimer = setInterval(function () {
      left -= 1;
      if (left <= 0) {
        clearCountdown();
        doCapture();
      } else {
        countdownEl.textContent = String(left);
      }
    }, 1000);
  });

  btnRetake.addEventListener("click", function () {
    setFeedback("", "success");
    showLiveMode();
  });

  btnNextPose.addEventListener("click", function () {
    if (poseIndex < poses.length - 1) {
      poseIndex += 1;
      setFeedback("", "success");
      renderDots();
      showLiveMode();
    }
  });

  btnCommit.addEventListener("click", function () {
    if (!employeeId) return;
    btnCommit.disabled = true;
    var fd = new FormData();
    fd.append("csrf_token", csrf);
    fd.append("employee_id", String(employeeId));
    fetch("/enrollment/wizard/commit", { method: "POST", body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) {
          setFeedback(data.message || "Gagal menyimpan.", "error");
          btnCommit.disabled = false;
          return;
        }
        doneSummaryEl.textContent = data.message;
        setFeedback("", "success");
        showStep(4);
      })
      .catch(function () {
        setFeedback("Gagal menghubungi server.", "error");
        btnCommit.disabled = false;
      });
  });
})();
