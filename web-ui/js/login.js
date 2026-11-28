/**
 * Login and first-run setup page enhancements.
 * Reuses ThemeManager and SVG icons from the shared Web UI utilities.
 */

import './utils/theme-manager.js';
import { EYE_ICON_SVG, EYE_SLASH_ICON_SVG } from './utils/icons.js';

const OIDC_ICON_SVG =
    '<svg class="icon" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
    '<path d="M11 7L9.6 8.4l2.6 2.6H2v2h10.2l-2.6 2.6L11 17l5-5-5-5zm9 12h-8v2h8c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2h-8v2h8v14z"/></svg>';

const oidcIcon = document.getElementById('oidc-login-icon');
if (oidcIcon) {
    oidcIcon.innerHTML = OIDC_ICON_SVG;
}

document.querySelectorAll('.password-toggle').forEach((toggle) => {
    const targetId = toggle.dataset.target || 'login-password';
    const input = document.getElementById(targetId);
    if (!input) return;
    toggle.innerHTML = EYE_ICON_SVG;
    toggle.addEventListener('click', () => {
        const reveal = input.type === 'password';
        input.type = reveal ? 'text' : 'password';
        toggle.innerHTML = reveal ? EYE_SLASH_ICON_SVG : EYE_ICON_SVG;
        toggle.setAttribute('aria-pressed', reveal ? 'true' : 'false');
        toggle.setAttribute('aria-label', reveal ? 'Hide password' : 'Show password');
    });
});

function validatePasswordComplexity(password) {
    const kinds = [/[A-Z]/, /[a-z]/, /\d/, /[!@#$%^&*]/].filter((re) => re.test(password)).length;
    return password.length >= 8 && kinds >= 3;
}

function initDesktopSetup() {
    const setupForm = document.getElementById('setup-form');
    if (!setupForm) return;

    let setupToken = '';
    const revealSetupForm = () => {
        const missingNotice = document.getElementById('setup-missing-token');
        if (missingNotice) missingNotice.classList.add('hidden');
        setupForm.classList.remove('hidden');
        const userInput = document.getElementById('setup-username');
        if (userInput && document.activeElement === document.body) {
            userInput.focus();
        }
    };

    const syncTokenFromLocation = () => {
        const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ''));
        const hashToken = hashParams.get('setup_token') || '';
        if (hashToken) {
            setupToken = hashToken;
            try {
                window.sessionStorage.setItem('qbm_setup_token', hashToken);
            } catch (_) {}
            // Strip the one-time setup token from the URL bar/history as soon as we read it.
            if (window.history?.replaceState) {
                window.history.replaceState(null, '', window.location.pathname + window.location.search);
            }
            revealSetupForm();
            return true;
        }
        if (!setupToken) {
            try {
                setupToken = window.sessionStorage.getItem('qbm_setup_token') || '';
            } catch (_) {}
            if (setupToken) {
                revealSetupForm();
                return true;
            }
        }
        return Boolean(setupToken);
    };

    window.addEventListener('hashchange', syncTokenFromLocation);
    syncTokenFromLocation();

    const baseUrl = (typeof window.__QBM_BASE_URL__ === 'string' ? window.__QBM_BASE_URL__ : '').replace(/\/+$/, '');

    setupForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        syncTokenFromLocation();
        if (!setupToken) return;
        const msg = document.getElementById('msg');
        const submitBtn = document.getElementById('setup-submit');
        const origLabel = submitBtn ? submitBtn.textContent : '';
        const showErr = (text) => {
            if (msg) {
                msg.textContent = text;
                msg.classList.remove('hidden');
            }
        };

        if (msg) {
            msg.textContent = '';
            msg.classList.add('hidden');
        }

        const username = setupForm.username.value.trim();
        const password = setupForm.password.value;
        const confirmPassword = setupForm.confirm_password.value;

        if (!/^[a-zA-Z0-9_-]{3,50}$/.test(username)) {
            showErr('Username must be 3-50 letters, numbers, underscores, or hyphens.');
            return;
        }
        if (password !== confirmPassword) {
            showErr('Passwords do not match.');
            return;
        }
        if (!validatePasswordComplexity(password)) {
            showErr('Password needs 8+ characters with 3 of: uppercase, lowercase, number, special (!@#$%^&*).');
            return;
        }

        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.textContent = 'Creating account...';
        }
        try {
            const resp = await fetch(`${baseUrl}/auth/setup`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ setup_token: setupToken, username, password }),
            });
            if (resp.ok) {
                try {
                    window.sessionStorage.removeItem('qbm_setup_token');
                } catch (_) {}
                window.location.href = `${baseUrl}/`;
                return;
            }
            let errText = '';
            try {
                const payload = await resp.json();
                errText = payload?.message || '';
            } catch (_) {
                errText = await resp.text();
            }
            showErr(errText || 'Setup failed. Please try again.');
        } catch (_) {
            showErr('Unable to reach the server. Please try again.');
        } finally {
            if (submitBtn) {
                submitBtn.disabled = false;
                submitBtn.textContent = origLabel;
            }
        }
    });
}

initDesktopSetup();
