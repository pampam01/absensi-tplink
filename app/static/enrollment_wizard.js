(function () {
  var root = document.getElementById("enrollment-wizard-root");
  if (!root) return;

  var csrf = root.getAttribute("data-csrf") || "";
  var modal = document.getElementById("wizard-modal");
  var btnOpen = document.getElementById("btn-open-wizard");
  var btnClose = document.getElementById("btn-close-wizard");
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
  var btnNextPose = document.getElementById("btn-next-pose");
  var btnCommit = document.getElementById("btn-commit-wizard");
  var btnDoneClose = document.getElementById("btn-done-close");

  var previewPrep = document.getElementById("camera-preview-prep");
  var previewCapture = document.getElementById("camera-preview-capture");
  var poseLabel = document.getElementById("current-pose-label");
  var poseHint = document.getElementById("current-pose-hint");
  var poseCaption = document.getElementById("camera-pose-caption");
  var selectedNameEl = document.getElementById("wizard-selected-name");
  var doneSummaryEl = document.getElementById("wizard-done-summary");
  var resultBox = document.getElementById("capture-result-box");
  var resultImg = document.getElementById("capture-result-img");
  var metricConf = document.getElementById("metric-yolo-conf");
  var metricSim = document.getElementById("metric-arcface-sim");
  var metricSharp = document.getElementById("metric-sharpness");

  var poses = [
    { key: "front", label: "Sesi 1 dari 5: Hadap Depan", hint: "Tatap lurus ke kamera Tapo dengan ekspresi wajar." },
    { key: "left", label: "Sesi 2 dari 5: Tengok Kiri", hint: "Putar kepala sedikit ke kiri, wajah tetap di dalam bingkai oval." },
    { key: "right", label: "Sesi 3 dari 5: Tengok Kanan", hint: "Putar kepala sedikit ke kanan, wajah tetap di dalam bingkai oval." },
    { key: "up", label: "Sesi 4 dari 5: Dongak Atas", hint: "Angkat dagu sedikit ke atas tanpa keluar bingkai oval." },
    { key: "down", label: "Sesi 5 dari 5: Tunduk Bawah", hint: "Tundukkan kepala sedikit ke bawah dengan pencahayaan merata." }
  ];

  var employeeId = null;
  var employeeName = "";
  var poseIndex = 0;
  var captured = {};
  var previewTimer = null;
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

  function showStep(n) {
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
      startPreview(previewCapture);
    } else {
      stopPreview();
    }
  }

  function renderPose() {
    var p = poses[poseIndex];
    poseLabel.textContent = p.label;
    poseHint.textContent = p.hint;
    poseCaption.textContent = p.label;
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
    var count = Object.keys(captured).length;
    btnNextPose.hidden = !captured[p.key] || poseIndex >= poses.length - 1;
    btnCommit.hidden = count < poses.length;
    btnCommit.disabled = count < poses.length;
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
    stopPreview();
    modal.hidden = true;
  }

  if (btnOpen) {
    btnOpen.addEventListener("click", function () {
      openWizard(null, "");
    });
  }
  if (btnClose) {
    btnClose.addEventListener("click", closeWizard);
  }
  if (btnDoneClose) {
    btnDoneClose.addEventListener("click", function () {
      closeWizard();
      window.location.reload();
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !modal.hidden) {
      closeWizard();
    }
  });

  var rowButtons = document.querySelectorAll("[data-enroll-emp-id]");
  rowButtons.forEach(function (btn) {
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
            setFeedback(data.message || "Gagal menyiapkan sesi karyawan.", "error");
          }
        })
        .catch(function () {
          openWizard(id, name);
        });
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
          setFeedback(data.message || "Gagal menyimpan data karyawan.", "error");
          return;
        }
        employeeId = data.id;
        employeeName = data.code + " - " + data.name;
        selectedNameEl.textContent = employeeName;
        setFeedback("Data karyawan tersimpan. Lanjut persiapan kamera.", "success");
        showStep(2);
      })
      .catch(function () {
        setFeedback("Koneksi ke server gagal saat menyimpan karyawan.", "error");
      });
  });

  btnStartCam.addEventListener("click", function () {
    setFeedback("", "success");
    poseIndex = 0;
    renderPose();
    showStep(3);
  });

  btnCapture.addEventListener("click", function () {
    if (!employeeId) return;
    var p = poses[poseIndex];
    btnCapture.disabled = true;
    btnCapture.textContent = "Memproses...";
    setFeedback("", "success");

    var fd = new FormData();
    fd.append("csrf_token", csrf);
    fd.append("employee_id", String(employeeId));
    fd.append("pose", p.key);

    fetch("/enrollment/wizard/capture", { method: "POST", body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) {
          setFeedback(data.message || "Pengambilan gagal, coba ulangi.", "error");
          return;
        }
        captured[p.key] = true;
        if (resultBox && data.preview_data_url) {
          resultImg.src = data.preview_data_url;
          metricConf.textContent = (data.det_confidence !== null ? data.det_confidence + "%" : "-");
          metricSim.textContent = (data.similarity_vs_front !== null ? (data.similarity_vs_front * 100).toFixed(1) + "% (cosine " + data.similarity_vs_front.toFixed(2) + ")" : "-");
          metricSharp.textContent = (data.sharpness !== null ? data.sharpness : "-");
          resultBox.hidden = false;
        }
        if (poseIndex < poses.length - 1) {
          setFeedback(p.label + " selesai. Cek hasil di bawah, lalu klik Lanjut.", "success");
        } else {
          setFeedback("Semua 5 pose berhasil direkam. Klik Simpan & Selesai.", "success");
        }
        renderPose();
      })
      .catch(function () {
        setFeedback("Gagal menghubungi server saat mengambil frame.", "error");
      })
      .finally(function () {
        btnCapture.disabled = false;
        btnCapture.textContent = captured[p.key] ? "Ambil Ulang Pose Ini" : "Ambil Pose";
      });
  });

  btnNextPose.addEventListener("click", function () {
    if (poseIndex < poses.length - 1) {
      poseIndex += 1;
      setFeedback("", "success");
      btnCapture.textContent = "Ambil Pose";
      renderPose();
    }
  });

  btnCommit.addEventListener("click", function () {
    if (!employeeId) return;
    btnCommit.disabled = true;
    btnCommit.textContent = "Menyimpan...";
    var fd = new FormData();
    fd.append("csrf_token", csrf);
    fd.append("employee_id", String(employeeId));
    fetch("/enrollment/wizard/commit", { method: "POST", body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) {
          setFeedback(data.message || "Gagal menyimpan 5 pose.", "error");
          btnCommit.disabled = false;
          btnCommit.textContent = "Simpan & Selesai";
          return;
        }
        doneSummaryEl.textContent = data.message || ("Lima template wajah terenkripsi untuk " + employeeName + " berhasil disimpan. Tidak ada foto mentah yang disimpan.");
        setFeedback("", "success");
        showStep(4);
      })
      .catch(function () {
        setFeedback("Gagal menghubungi server saat menyimpan template.", "error");
        btnCommit.disabled = false;
        btnCommit.textContent = "Simpan & Selesai";
      });
  });
})();
