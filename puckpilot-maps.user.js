// ==UserScript==
// @name         Puckpilot: straight up and down in Google Maps
// @namespace    puckpilot
// @version      1.0
// @license      GPL-3.0-or-later
// @description  Makes Puckpilot's lift (Ctrl + wheel) change the height instead of moving along the line of sight.
// @match        https://www.google.com/maps*
// @match        https://www.google.de/maps*
// @match        https://maps.google.com/*
// @run-at       document-start
// @grant        none
// ==/UserScript==

// Copyright (C) 2026 raba
// SPDX-License-Identifier: GPL-3.0-or-later

// Maps zooms towards the ground under the pointer. For a vertical move that has to be the point
// right below the camera. In a tilted view it lies below the visible picture, so the wheel event
// is sent again with that position. Nothing leaves the page.
(function () {
    'use strict';

    function camera() {
        const at = (location.pathname.match(/@([^/]+)/) || [])[1] || '';
        const value = (unit) => parseFloat((at.match(new RegExp('(?:^|,)([\\d.]+)' + unit + '(?=,|$)')) || [])[1]);
        return { tilt: value('t') || 0, fov: value('y') || 35 };
    }

    function mapCanvas() {
        let best = null, size = 0;
        for (const c of document.querySelectorAll('canvas')) {
            const r = c.getBoundingClientRect();
            if (r.width * r.height > size) { best = c; size = r.width * r.height; }
        }
        return best;
    }

    window.addEventListener('wheel', (e) => {
        if (!e.isTrusted || !e.ctrlKey) return;
        const { tilt, fov } = camera();
        const canvas = mapCanvas();
        if (!canvas || tilt > 85) return;          // Street View looks at the horizon
        e.preventDefault();
        e.stopImmediatePropagation();
        const r = canvas.getBoundingClientRect(), rad = Math.PI / 180;
        const below = r.height / 2 / Math.tan(fov / 2 * rad) * Math.tan(tilt * rad);
        canvas.dispatchEvent(new WheelEvent('wheel', {
            deltaY: e.deltaY, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 + below,
            bubbles: true, cancelable: true, composed: true,
        }));
    }, { capture: true, passive: false });
})();
