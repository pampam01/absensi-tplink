(function () {
  var toggle = document.getElementById("menu-toggle");
  var sidebar = document.getElementById("sidebar");
  if (toggle && sidebar) {
    toggle.addEventListener("click", function () {
      var opened = sidebar.classList.toggle("open");
      toggle.setAttribute("aria-expanded", opened ? "true" : "false");
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && sidebar.classList.contains("open")) {
        sidebar.classList.remove("open");
        toggle.setAttribute("aria-expanded", "false");
      }
    });
  }

  var healthRoot = document.getElementById("live-health-status");
  if (healthRoot) {
    fetch("/api/health", { credentials: "same-origin" })
      .then(function (resp) {
        if (!resp.ok) {
          throw new Error("HTTP " + resp.status);
        }
        return resp.json();
      })
      .then(function (data) {
        var el = document.getElementById("health-summary-text");
        if (el) {
          el.textContent =
            "DB: " +
            (data.database.ok ? "Aktif" : "Gangguan") +
            " | Antrean kamera: " +
            data.session.queue_length;
        }
      })
      .catch(function () {
        var el = document.getElementById("health-summary-text");
        if (el) {
          el.textContent = "Status kesehatan belum dapat dimuat ulang.";
        }
      });
  }
})();
