/* Electrofuse Global UI Interactions */
document.addEventListener("DOMContentLoaded", () => {
  // 1. Mobile navigation drawer
  const menuBtn = document.getElementById("mobileMenuBtn");
  const drawer = document.getElementById("mobileDrawer");
  if (menuBtn && drawer) {
    menuBtn.addEventListener("click", () => {
      const isOpen = drawer.classList.toggle("open");
      menuBtn.setAttribute("aria-expanded", String(isOpen));
    });
    drawer.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => {
        drawer.classList.remove("open");
        menuBtn.setAttribute("aria-expanded", "false");
      });
    });
  }

  // 2. Toast auto-dismiss and manual close
  const toastContainer = document.getElementById("toastContainer");
  window.showToast = (message, level = "info", duration = 4500) => {
    if (!toastContainer) return;
    const toast = document.createElement("div");
    toast.className = `toast toast-${level}`;
    toast.setAttribute("role", "status");

    const text = document.createElement("span");
    text.textContent = message;

    const closeBtn = document.createElement("button");
    closeBtn.className = "toast-close";
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Dismiss notification");
    closeBtn.textContent = "×";
    closeBtn.addEventListener("click", () => toast.remove());

    toast.appendChild(text);
    toast.appendChild(closeBtn);
    toastContainer.appendChild(toast);

    if (duration > 0) {
      window.setTimeout(() => toast.remove(), duration);
    }
  };

  document.querySelectorAll(".toast .toast-close").forEach((btn) => {
    btn.addEventListener("click", () => btn.closest(".toast")?.remove());
  });
  document.querySelectorAll(".toast[data-autohide='true']").forEach((el) => {
    window.setTimeout(() => el.remove(), 5000);
  });

  // 3. FAQ accordion
  document.querySelectorAll(".faq-item").forEach((item) => {
    const trigger = item.querySelector(".faq-question");
    const panel = item.querySelector(".faq-answer");
    if (!trigger || !panel) return;
    trigger.addEventListener("click", () => {
      const opening = !item.classList.contains("open");
      item.classList.toggle("open", opening);
      trigger.setAttribute("aria-expanded", String(opening));
      panel.style.maxHeight = opening ? `${panel.scrollHeight}px` : "0px";
    });
  });

  // 4. Upcoming-phase buttons show clear informational toast
  document.querySelectorAll("[data-phase-notice]").forEach((el) => {
    el.addEventListener("click", (evt) => {
      evt.preventDefault();
      window.showToast(el.getAttribute("data-phase-notice"), "info", 4200);
    });
  });

  // 5. Subtle page-loading progress bar on normal navigation
  const progressBar = document.getElementById("pageProgress");
  if (progressBar) {
    document.querySelectorAll("a[href]").forEach((a) => {
      const href = a.getAttribute("href") || "";
      if (href.startsWith("/") && !href.startsWith("//") && !a.hasAttribute("data-phase-notice")) {
        a.addEventListener("click", () => {
          progressBar.style.width = "70%";
        });
      }
    });
  }
});

