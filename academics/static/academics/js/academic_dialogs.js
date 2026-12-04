/* ============================================================
   academics/static/academics/js/academic_dialogs.js   (REBUILT)

   Edit / Deactivate / Activate / Delete windows for the
   Departments, Subjects, Sections and Teaching Assignments pages.

   - Uses the browser's own <dialog> window. Nothing on the site
     (old CSS, other scripts) can leave it hidden.
   - If a window cannot open, it falls back to the plain behaviour
     (normal Edit page, or the browser's confirm box), so a button
     is never dead.
   - Backend and URLs are NOT changed.
   - Also makes sure the old "Add" window (.modal) is never stuck
     hidden after it is opened.
   ============================================================ */
(function () {
    "use strict";

    if (window.__acxLoaded) return;
    window.__acxLoaded = true;

    var locks = 0;

    /* ---------- small helpers ---------- */

    function make(tag, cls, text) {
        var n = document.createElement(tag);
        if (cls) n.className = cls;
        if (text) n.textContent = text;
        return n;
    }

    function lock() {
        locks += 1;
        document.documentElement.classList.add("acx-lock");
    }

    function unlock() {
        locks = Math.max(0, locks - 1);
        if (!locks) document.documentElement.classList.remove("acx-lock");
    }

    /* Open a <dialog>. Returns false if it could not be shown. */
    function openDialog(dlg, trigger) {
        if (typeof HTMLDialogElement !== "function" || !dlg.showModal) return false;

        document.body.appendChild(dlg);

        try {
            dlg.showModal();
        } catch (err) {
            dlg.remove();
            return false;
        }

        if (window.getComputedStyle(dlg).display === "none") {
            try { dlg.close(); } catch (err2) { /* ignore */ }
            dlg.remove();
            return false;
        }

        lock();

        dlg.addEventListener("close", function () {
            unlock();
            dlg.remove();
            if (trigger && document.contains(trigger) && trigger.focus) trigger.focus();
        });

        /* click on the dark backdrop closes it (the dialog has no padding,
           so only the backdrop can be the click target) */
        dlg.addEventListener("mousedown", function (e) {
            if (e.target === dlg) dlg.close();
        });

        return true;
    }

    function closeDialog(dlg) {
        try { dlg.close(); } catch (err) { dlg.remove(); }
    }

    /* ---------- confirm window (Deactivate / Activate / Delete) ---------- */

    function nounOf(form) {
        var root = form.closest("[data-directory]");
        return (root && root.dataset.noun) || "record";
    }

    function nameOf(form) {
        var row = form.closest("[data-row], tr");
        if (!row) return "";
        var c = row.querySelector(".cell-title, .cell-code, .user-name, td");
        return c ? c.textContent.replace(/\s+/g, " ").trim().slice(0, 80) : "";
    }

    function kindOf(form) {
        var action = form.getAttribute("action") || "";
        if (form.classList.contains("delete-form") || /\/delete\/?$/.test(action)) return "delete";
        if (form.querySelector(".btn-deactivate")) return "deactivate";
        if (form.querySelector(".btn-activate")) return "activate";
        if (form.classList.contains("status-form") || /\/toggle\/?$/.test(action)) return "deactivate";
        return "generic";
    }

    function describe(form) {
        var kind = kindOf(form);
        var noun = nounOf(form);
        var name = nameOf(form);
        var note = form.getAttribute("data-confirm") || "";

        if (kind === "delete") {
            return {
                kind: kind, tone: "bad", icon: "bi-trash3",
                title: "Delete this " + noun + "?",
                name: name,
                text: "It will be removed permanently and this cannot be undone. " +
                      "If other records still use it, it cannot be deleted. Deactivate it instead.",
                yes: "Yes, delete"
            };
        }
        if (kind === "deactivate") {
            return {
                kind: kind, tone: "warn", icon: "bi-pause-circle",
                title: "Deactivate this " + noun + "?",
                name: name,
                text: "It stays in the system but is marked Inactive. You can activate it again at any time.",
                yes: "Yes, deactivate"
            };
        }
        if (kind === "activate") {
            return {
                kind: kind, tone: "ok", icon: "bi-check-circle",
                title: "Activate this " + noun + "?",
                name: name,
                text: "It will be marked Active again.",
                yes: "Yes, activate"
            };
        }
        return {
            kind: kind, tone: "warn", icon: "bi-question-circle",
            title: "Please confirm",
            name: "",
            text: note || "Are you sure?",
            yes: "Yes, continue"
        };
    }

    function askConfirm(form, trigger) {
        var d = describe(form);

        var dlg = make("dialog", "acx-dialog acx-confirm");
        dlg.setAttribute("aria-labelledby", "acx-confirm-title");

        var body = make("div", "acx-confirm-body");
        var icon = make("div", "acx-confirm-icon is-" + d.tone);
        icon.appendChild(make("i", "bi " + d.icon));
        icon.firstChild.setAttribute("aria-hidden", "true");

        var text = make("div", "acx-confirm-text");
        var h = make("h3", "", d.title);
        h.id = "acx-confirm-title";
        text.appendChild(h);

        if (d.name) {
            var p1 = make("p", "acx-confirm-name");
            p1.appendChild(make("strong", "", d.name));
            text.appendChild(p1);
        }
        text.appendChild(make("p", "", d.text));

        body.appendChild(icon);
        body.appendChild(text);

        var foot = make("div", "acx-foot");
        var cancel = make("button", "acx-btn acx-btn--ghost acx-cancel", "Cancel");
        cancel.type = "button";
        var yes = make("button", "acx-btn acx-btn--" + d.tone, d.yes);
        yes.type = "button";
        foot.appendChild(cancel);
        foot.appendChild(yes);

        dlg.appendChild(body);
        dlg.appendChild(foot);

        cancel.addEventListener("click", function () { closeDialog(dlg); });

        yes.addEventListener("click", function () {
            yes.disabled = true;
            cancel.disabled = true;
            yes.textContent = "Please wait…";
            form.dataset.acxOk = "1";
            form.submit();          /* plain form post: same URL, same CSRF token */
        });

        if (!openDialog(dlg, trigger)) {
            /* the window could not open: use the browser's own box */
            if (window.confirm(d.title + (d.name ? "\n" + d.name : "") + "\n\n" + d.text)) {
                form.dataset.acxOk = "1";
                form.submit();
            }
            return;
        }

        cancel.focus();
    }

    /* ---------- edit window ---------- */

    function findForm(doc) {
        var forms = doc.querySelectorAll("form");
        for (var i = 0; i < forms.length; i++) {
            var f = forms[i];
            if (f.closest(".sidebar, .topbar, nav, header")) continue;
            if (f.classList.contains("delete-form") || f.classList.contains("status-form")) continue;
            if (f.querySelector('input[name="csrfmiddlewaretoken"]') &&
                f.querySelector('button[type="submit"], input[type="submit"]')) return f;
        }
        return null;
    }

    function fillEdit(box, url, html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        var form = findForm(doc);
        if (!form) throw new Error("no form");

        var wrap = form.closest("[data-update-dialog], .update-card, .edit-card");
        box.innerHTML = (wrap || form).innerHTML;

        var f = box.querySelector("form");
        if (!f) throw new Error("no form after fill");
        f.setAttribute("action", url);
        f.setAttribute("method", "post");

        var bad = box.querySelector(".error:not(:empty), .errorlist, .text-danger");
        if (bad && bad.scrollIntoView) bad.scrollIntoView({ block: "center" });
        else {
            var first = box.querySelector('input:not([type="hidden"]):not([type="checkbox"]), select, textarea');
            if (first) setTimeout(function () { first.focus(); }, 60);
        }
    }

    function openEdit(url, trigger) {
        var dlg = make("dialog", "acx-dialog acx-edit");
        dlg.setAttribute("aria-label", "Edit");
        var box = make("div", "acx-edit-box");
        box.innerHTML = '<div class="acx-loading" role="status"><span class="acx-spin" aria-hidden="true"></span>Loading…</div>';
        dlg.appendChild(box);
        dlg._url = url;

        if (!openDialog(dlg, trigger)) {
            window.location.href = url;     /* normal edit page */
            return;
        }

        fetch(url, {
            credentials: "same-origin",
            headers: { "X-Requested-With": "XMLHttpRequest" }
        })
            .then(function (res) {
                if (!res.ok || res.redirected) throw new Error("unavailable");
                return res.text();
            })
            .then(function (html) { fillEdit(box, url, html); })
            .catch(function () {
                closeDialog(dlg);
                window.location.href = url;
            });
    }

    function submitEdit(form, dlg) {
        var box = dlg.querySelector(".acx-edit-box");
        var url = dlg._url;
        var btn = form.querySelector('button[type="submit"]');
        var label = btn ? btn.innerHTML : "";

        if (btn) { btn.disabled = true; btn.textContent = "Saving…"; }

        fetch(url, {
            method: "POST",
            body: new FormData(form),
            credentials: "same-origin",
            redirect: "manual",             /* do not follow: keeps the green "updated" message for the next page */
            headers: { "X-Requested-With": "XMLHttpRequest" }
        })
            .then(function (res) {
                if (res.type === "opaqueredirect" || (res.status >= 300 && res.status < 400)) {
                    window.location.reload();
                    return null;
                }
                if (!res.ok) throw new Error("bad status");
                return res.text().then(function (html) { fillEdit(box, url, html); });
            })
            .catch(function () {
                if (btn) { btn.disabled = false; btn.innerHTML = label; }
                form.submit();              /* last resort: normal post */
            });
    }

    /* ---------- events (delegated, capture phase = we run first) ---------- */

    document.addEventListener("click", function (e) {
        var inDialog = e.target.closest && e.target.closest(".acx-dialog");

        if (inDialog) {
            var closer = e.target.closest(
                ".acx-dialog [data-close-modal], .acx-dialog [data-close-edit], .acx-dialog .close-btn, " +
                ".acx-edit .modal-footer-modern .btn-secondary"
            );
            if (closer) {
                e.preventDefault();
                closeDialog(inDialog);
            }
            return;
        }

        if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;

        var a = e.target.closest && e.target.closest("a.btn-edit, a[data-edit-link]");
        if (!a) return;
        var href = a.getAttribute("href");
        if (!href || href.charAt(0) === "#") return;

        e.preventDefault();
        e.stopImmediatePropagation();
        openEdit(href, a);
    }, true);

    document.addEventListener("submit", function (e) {
        var form = e.target;
        if (!form || !form.matches) return;

        /* the form inside the Edit window */
        var dlg = form.closest && form.closest(".acx-edit");
        if (dlg) {
            e.preventDefault();
            e.stopImmediatePropagation();
            submitEdit(form, dlg);
            return;
        }

        /* Deactivate / Activate / Delete / any form with data-confirm */
        if (!form.matches("form.delete-form, form.status-form, form[data-confirm]")) return;
        if (form.dataset.acxOk === "1") return;

        e.preventDefault();
        e.stopImmediatePropagation();        /* stops academics.js from also showing window.confirm */
        askConfirm(form, document.activeElement);
    }, true);

    /* ---------- safety net for the old "Add" window (.modal) ---------- */
    /* If something else keeps it hidden after "show" is added, force it visible.
       When it is closed again, take the force away. */

    function isOpen(m) {
        return m.classList.contains("show") || m.getAttribute("aria-hidden") === "false";
    }

    function syncModal(m) {
        if (!isOpen(m)) {
            m.style.removeProperty("display");
        } else if (window.getComputedStyle(m).display === "none") {
            m.style.setProperty("display", "flex", "important");
        }
    }

    function guard(m) {
        if (m._acxGuard) return;
        m._acxGuard = true;
        new MutationObserver(function () { syncModal(m); })
            .observe(m, { attributes: true, attributeFilter: ["class", "aria-hidden"] });
        syncModal(m);
    }

    function guardAll() {
        document.querySelectorAll(".modal").forEach(guard);
    }

    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", guardAll);
    else guardAll();
})();