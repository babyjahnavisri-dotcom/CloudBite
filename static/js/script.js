/**
 * CloudBite Frontend Client Helpers
 * Communicates with Flask REST APIs using fetch() + CSRF headers.
 */

window.CloudBite = (() => {
  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  function setCsrfToken(token) {
    if (!token) return;
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) meta.setAttribute("content", token);
  }

  function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatCurrency(val) {
    const num = Number(val || 0);
    return `₹${num.toFixed(2)}`;
  }

  function statusBadge(status) {
    const slug = String(status || "Pending")
      .toLowerCase()
      .replace(/\s+/g, "-");
    return `<span class="cb-status cb-status-${escapeHtml(slug)}">${escapeHtml(status)}</span>`;
  }

  function toast(message, type = "info") {
    let container = document.getElementById("cb-toast-container");
    if (!container) {
      container = document.createElement("div");
      container.id = "cb-toast-container";
      container.className = "cb-toast-container";
      document.body.appendChild(container);
    }
    const el = document.createElement("div");
    el.className = `cb-toast ${type}`;
    el.innerHTML = `<span>${escapeHtml(message)}</span><button type="button" class="btn-close btn-close-white btn-sm" aria-label="Close"></button>`;
    el.querySelector("button").addEventListener("click", () => el.remove());
    container.appendChild(el);
    setTimeout(() => {
      if (el.parentNode) el.remove();
    }, 4500);
  }

  async function api(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = Object.assign(
      { Accept: "application/json" },
      options.headers || {}
    );

    if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
      headers["X-CSRF-Token"] = getCsrfToken();
      if (options.body && !(options.body instanceof FormData)) {
        headers["Content-Type"] = "application/json";
      }
    }

    const res = await fetch(url, {
      credentials: "same-origin",
      ...options,
      method,
      headers,
      body:
        options.body &&
        typeof options.body === "object" &&
        !(options.body instanceof FormData)
          ? JSON.stringify(options.body)
          : options.body,
    });

    const data = await res.json().catch(() => ({}));
    if (data && data.csrf_token) {
      setCsrfToken(data.csrf_token);
    }

    if (!res.ok) {
      const err = new Error(data.error || `Request failed (${res.status})`);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  async function refreshCartBadge() {
    try {
      const data = await api("/api/cart");
      const count = data.cart ? data.cart.item_count || 0 : 0;
      document.querySelectorAll("[data-cart-badge]").forEach((el) => {
        el.textContent = count;
        el.style.display = count > 0 ? "inline-block" : "none";
      });
      return data.cart;
    } catch {
      return null;
    }
  }

  async function addToCart(restaurantId, itemId, quantity = 1) {
    try {
      const data = await api("/api/cart/items", {
        method: "POST",
        body: { restaurant_id: restaurantId, item_id: itemId, quantity },
      });
      toast(data.message || "Added to cart!", "success");
      await refreshCartBadge();
      return data.cart;
    } catch (err) {
      if (err.status === 409 && err.data && err.data.code === "DIFFERENT_RESTAURANT") {
        const confirmed = window.confirm(
          "Your cart contains items from another restaurant. Replace your cart with this item?"
        );
        if (confirmed) {
          const data = await api("/api/cart/items", {
            method: "POST",
            body: {
              restaurant_id: restaurantId,
              item_id: itemId,
              quantity,
              replace_cart: true,
            },
          });
          toast(data.message || "Cart updated!", "success");
          await refreshCartBadge();
          return data.cart;
        }
        return null;
      }
      toast(err.message || "Could not add item to cart.", "error");
      throw err;
    }
  }

  async function logout() {
    try {
      await api("/api/logout", { method: "POST" });
      toast("Logged out successfully.", "success");
      window.location.href = "/";
    } catch (err) {
      toast(err.message || "Logout failed.", "error");
    }
  }

  async function loadNotifications() {
    const listEl = document.getElementById("cb-notif-list");
    const badgeEl = document.getElementById("cb-notif-badge");
    if (!listEl) return;
    try {
      const data = await api("/api/notifications");
      const notifs = data.notifications || [];
      if (badgeEl) {
        badgeEl.textContent = data.unread_count || 0;
        badgeEl.style.display = data.unread_count > 0 ? "inline-block" : "none";
      }
      if (!notifs.length) {
        listEl.innerHTML = `<div class="p-3 text-center text-muted small">No notifications yet.</div>`;
        return;
      }
      listEl.innerHTML = notifs
        .slice(0, 8)
        .map(
          (n) => `
        <div class="p-2 border-bottom ${n.is_read ? "opacity-75" : "bg-light"}">
          <div class="small fw-semibold">${escapeHtml(n.message)}</div>
          <div class="d-flex justify-content-between align-items-center mt-1">
            <span class="text-muted" style="font-size:0.72rem">${escapeHtml(n.channel)} • ${new Date(n.created_at).toLocaleString()}</span>
            ${
              n.order_id
                ? `<a class="small text-decoration-none fw-bold" style="color:var(--cb-orange)" href="/track-order/${encodeURIComponent(n.order_id)}">Track</a>`
                : ""
            }
          </div>
        </div>`
        )
        .join("");
    } catch {
      // Ignore when logged out
    }
  }

  async function markAllNotificationsRead() {
    try {
      await api("/api/notifications/read-all", { method: "PUT" });
      await loadNotifications();
      toast("Notifications marked as read.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    refreshCartBadge();
    const logoutBtn = document.getElementById("cb-logout-btn");
    if (logoutBtn) {
      logoutBtn.addEventListener("click", (e) => {
        e.preventDefault();
        logout();
      });
    }
    const notifBtn = document.getElementById("cb-notif-dropdown-btn");
    if (notifBtn) {
      notifBtn.addEventListener("click", loadNotifications);
    }
    const readAllBtn = document.getElementById("cb-mark-all-read");
    if (readAllBtn) {
      readAllBtn.addEventListener("click", (e) => {
        e.preventDefault();
        markAllNotificationsRead();
      });
    }
  });

  return {
    api,
    toast,
    escapeHtml,
    formatCurrency,
    statusBadge,
    refreshCartBadge,
    addToCart,
    logout,
    loadNotifications,
  };
})();
