(() => {
    "use strict";
    const form = document.getElementById("login");
    const input = document.getElementById("token");
    const button = form.querySelector("button");
    const message = document.getElementById("message");
    let inFlight = false;
    let queuedToken = null;

    const revealManual = () => document.documentElement.classList.remove("auto-signin");

    async function signIn(rawToken) {
        const token = typeof rawToken === "string" ? rawToken.trim() : "";
        if (!token) {
            revealManual();
            input.value = "";
            message.textContent = "Paste a launch token from your terminal launch link, or re-open EDID Wizard from your application menu.";
            if (!button.disabled) input.focus();
            return;
        }
        if (inFlight || button.disabled) return;
        input.value = "";
        inFlight = true;
        button.disabled = true;
        message.textContent = "Opening the local editor…";
        try {
            const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || "";
            const response = await fetch("/api/login", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrfToken,
                },
                credentials: "same-origin",
                mode: "same-origin",
                referrerPolicy: "same-origin",
                redirect: "error",
                body: JSON.stringify({token}),
            });
            let session = null;
            const contentType = (response.headers.get("Content-Type") || "").toLowerCase();
            if (contentType.includes("application/json")) {
                try {
                    session = await response.json();
                } catch {
                    session = null;
                }
            }
            if (response.ok && session?.success === true && session.csrf_token) {
                location.replace("/");
                return;
            }
            const serverError = typeof session?.error === "string" && session.error.trim()
                ? session.error.trim()
                : "";
            const isCsrfFailure = session?.code === "csrf_token_invalid" ||
                /csrf|security token/i.test(serverError);
            if (isCsrfFailure) {
                message.textContent = (serverError ? serverError + " " : "") +
                    "Make sure your browser allows cookies for 127.0.0.1 / localhost, then reload this page.";
            } else if (serverError) {
                message.textContent = serverError;
            } else if (response.status === 401) {
                message.textContent = "Invalid launch token. Re-open EDID Wizard from your application menu, or paste the token from your current terminal launch link.";
            } else if (response.status === 403) {
                message.textContent = "Could not verify your browser session (HTTP 403). Make sure cookies are allowed for 127.0.0.1 / localhost, then reload this page.";
            } else if (response.status >= 500) {
                message.textContent = "The local EDID Wizard server returned an error (HTTP " + response.status + "). Check the terminal output or reload this page.";
            } else {
                message.textContent = "Could not sign in (HTTP " + response.status + "). Reload this page or re-launch EDID Wizard.";
            }
        } catch {
            message.textContent = "The local EDID Wizard server is not responding. Start EDID Wizard again.";
        }
        revealManual();
        inFlight = false;
        button.disabled = false;
        if (queuedToken !== null) {
            const next = queuedToken;
            queuedToken = null;
            signIn(next);
            return;
        }
        input.focus();
    }

    function exchange() {
        if (!location.hash) {
            revealManual();
            return;
        }
        const values = new URLSearchParams(location.hash.slice(1)).getAll("token");
        history.replaceState(null, "", "/");
        if (values.length !== 1) {
            revealManual();
            return;
        }
        const token = values[0].trim();
        if (!token) {
            revealManual();
            return;
        }
        if (inFlight) {
            queuedToken = token;
            return;
        }
        signIn(token);
    }

    form.addEventListener("submit", event => {
        event.preventDefault();
        signIn(input.value.trim());
    });
    window.addEventListener("hashchange", exchange);
    exchange();
})();
