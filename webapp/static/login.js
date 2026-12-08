(function () {
  "use strict";
  const form = document.getElementById("login-form");
  const err = document.getElementById("error");
  const btn = document.getElementById("submit");
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    err.textContent = "";
    btn.disabled = true;
    try {
      const r = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Requested-With": "heatpump-web" },
        body: JSON.stringify({ email: document.getElementById("email").value, password: document.getElementById("password").value }),
      });
      if (r.ok) { window.location.href = "/"; return; }
      const body = await r.json().catch(() => ({}));
      err.textContent = typeof body.detail === "string" ? body.detail : "Sign-in failed.";
    } catch (_) {
      err.textContent = "The server could not be reached.";
    } finally {
      btn.disabled = false;
    }
  });
})();
