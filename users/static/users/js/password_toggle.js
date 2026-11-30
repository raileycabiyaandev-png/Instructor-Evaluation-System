/* users/js/password_toggle.js
   Adds a "show / hide password" eye button to every password box
   inside the Add student / Add instructor windows ([data-modal]).
   No change to forms.py is needed: the script wraps the existing input. */
(function () {
    'use strict';

    var ICON_SHOW = 'bi-eye';        // password is hidden -> click to show
    var ICON_HIDE = 'bi-eye-slash';  // password is visible -> click to hide

    /* Show or hide the password and update the button to match */
    function setVisible(input, button, visible) {
        input.type = visible ? 'text' : 'password';
        button.setAttribute('aria-pressed', visible ? 'true' : 'false');
        button.setAttribute('aria-label', visible ? 'Hide password' : 'Show password');
        button.querySelector('i').className = 'bi ' + (visible ? ICON_HIDE : ICON_SHOW);
    }

    /* Wrap one password input and add the eye button next to it */
    function build(input) {
        if (input.closest('.password-field')) return;   // already done

        var wrap = document.createElement('div');
        wrap.className = 'password-field';
        input.parentNode.insertBefore(wrap, input);
        wrap.appendChild(input);

        var button = document.createElement('button');
        button.type = 'button';                          // never submits the form
        button.className = 'password-toggle';
        button.setAttribute('aria-pressed', 'false');
        button.setAttribute('aria-label', 'Show password');

        var icon = document.createElement('i');
        icon.className = 'bi ' + ICON_SHOW;
        icon.setAttribute('aria-hidden', 'true');
        button.appendChild(icon);
        wrap.appendChild(button);

        /* Keep the cursor in the box when the mouse clicks the eye */
        button.addEventListener('mousedown', function (e) { e.preventDefault(); });
        button.addEventListener('click', function () {
            setVisible(input, button, input.type === 'password');
        });

        /* Hide the password again whenever the window is closed */
        var modal = input.closest('[data-modal]');
        if (modal && 'MutationObserver' in window) {
            new MutationObserver(function () {
                if (!modal.classList.contains('show')) setVisible(input, button, false);
            }).observe(modal, { attributes: true, attributeFilter: ['class'] });
        }
    }

    function init() {
        var inputs = document.querySelectorAll('[data-modal] input[type="password"]');
        Array.prototype.forEach.call(inputs, build);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();