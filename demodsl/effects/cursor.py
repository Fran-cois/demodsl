"""Cursor overlay — injects a visible fake cursor into the browser page."""

from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

# SVG pointer arrow (classic cursor shape), URL-encoded for use in CSS
_POINTER_SVG = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='28' height='28' "
    "viewBox='0 0 28 28'%3E%3Cpath d='M2 2l10 24 3-9 9-3z' fill='{color}' "
    "stroke='white' stroke-width='1.5' stroke-linejoin='round'/%3E%3C/svg%3E"
)

# Windows XP cursor — classic white arrow with black outline and shadow
_XP_CURSOR_SVG = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='32' height='32' "
    "viewBox='0 0 32 32'%3E"
    "%3Cdefs%3E%3Cfilter id='s'%3E%3CfeDropShadow dx='1' dy='1' "
    "stdDeviation='0.5' flood-opacity='0.35'/%3E%3C/filter%3E%3C/defs%3E"
    "%3Cpath d='M3 1L3 27L9.5 20L15 30L19 28L13.5 18L22 18Z' "
    "fill='white' stroke='black' stroke-width='1.2' "
    "stroke-linejoin='miter' filter='url(%23s)'/%3E%3C/svg%3E"
)


class CursorOverlay:
    """Manages a fake CSS cursor overlay injected into the browser page.

    The cursor is a ``position: fixed`` element captured by Playwright's
    built-in video recording.  It exposes two JS globals:

    * ``window.__demodsl_cursor_move(x, y)`` — animate cursor to (x, y)
    * ``window.__demodsl_cursor_click()``     — play click visual effect
    """

    def __init__(self, config: dict[str, Any], *, human: Any | None = None) -> None:
        self.visible = config.get("visible", True)
        self.style = config.get("style", "dot")
        self.color = config.get("color", "#2563eb" if self.style == "magic" else "#ef4444")
        self.size = config.get("size", 20)
        self.click_effect = config.get("click_effect", "ripple")
        self.smooth = config.get("smooth", 0.4)
        self.bezier = config.get("bezier", True)
        # Human motor profile: overshoot on arrival + micro-drift while resting.
        # All-zero (the default) reproduces the previous robot motion exactly.
        self._human_motion = human is not None
        self._motor = (
            human.cursor_params()
            if human is not None
            else {
                "overshoot_ratio": 0.0,
                "overshoot_max": 0.0,
                "settle_ms": 0.0,
                "drift_px": 0.0,
                "drift_period_ms": 1200.0,
            }
        )
        # Last injection script, replayed when the page loses the helpers
        # (client-side navigation / SPA re-render wipes ``window``).
        self._script: str | None = None

    def inject(self, evaluate_js: Any) -> None:
        """Inject the cursor overlay element and helper JS functions."""
        if not self.visible:
            return
        self._script = self._build_script()
        evaluate_js(self._script)
        logger.debug(
            "Cursor overlay injected (style=%s, color=%s, bezier=%s, overshoot=%.1fpx)",
            self.style,
            self.color,
            self.bezier,
            self._motor["overshoot_max"],
        )

    def _build_script(self) -> str:
        """Build the JS that installs the cursor element and its helpers."""
        magic_style_css = ""
        magic_helpers = ""
        magic_frame_js = ""
        magic_target_js = ""
        if self.style == "xp":
            cursor_css = (
                f"width:{self.size}px; height:{self.size}px; "
                f'background:url("{_XP_CURSOR_SVG}") no-repeat top left/contain; '
                "border-radius:0;"
            )
        elif self.style == "pointer":
            svg_url = _POINTER_SVG.replace("{color}", self.color.replace("#", "%23"))
            cursor_css = (
                f"width:{self.size}px; height:{self.size}px; "
                f'background:url("{svg_url}") no-repeat center/contain; '
                "border-radius:0;"
            )
        elif self.style == "magic":
            cursor_css = (
                f"width:{self.size}px; height:{self.size}px; "
                "border-radius:50%; "
                "background:radial-gradient(circle at 36% 30%, white 0 9%, "
                f"#93c5fd 18%, {self.color} 46%, #4f46e5 68%, transparent 72%); "
                f"border:1px solid {self.color}; "
                f"box-shadow:0 0 0 5px {self.color}24, 0 0 16px {self.color}cc, "
                "0 0 30px #60a5fa88;"
            )
            magic_style_css = f"""
                #__demodsl_cursor[data-style="magic"] {{
                    isolation:isolate;
                    animation:__demodsl_magic_breathe 1.6s ease-in-out infinite;
                }}
                #__demodsl_cursor[data-style="magic"]::before,
                #__demodsl_cursor[data-style="magic"]::after {{
                    content:""; position:absolute; pointer-events:none;
                    background:white; filter:drop-shadow(0 0 4px {self.color});
                    clip-path:polygon(50% 0,61% 39%,100% 50%,61% 61%,50% 100%,
                                      39% 61%,0 50%,39% 39%);
                }}
                #__demodsl_cursor[data-style="magic"]::before {{
                    width:10px; height:10px; right:-7px; top:-6px;
                    animation:__demodsl_magic_twinkle 1.1s ease-in-out infinite;
                }}
                #__demodsl_cursor[data-style="magic"]::after {{
                    width:6px; height:6px; left:-6px; bottom:-4px;
                    animation:__demodsl_magic_twinkle 1.1s .35s ease-in-out infinite;
                }}
                .__demodsl_magic_particle {{
                    position:fixed; z-index:199997; width:7px; height:7px;
                    border-radius:50%; pointer-events:none;
                    background:radial-gradient(circle, white 0 18%, #93c5fd 38%,
                                                {self.color} 66%, transparent 72%);
                    box-shadow:0 0 8px {self.color};
                    animation:__demodsl_magic_trail .62s ease-out forwards;
                }}
                .__demodsl_magic_burst {{
                    position:fixed; z-index:199998; width:8px; height:8px;
                    border-radius:50%; pointer-events:none;
                    background:white; box-shadow:0 0 8px #60a5fa, 0 0 14px {self.color};
                    animation:__demodsl_magic_burst .55s cubic-bezier(.2,.8,.2,1) forwards;
                }}
                .__demodsl_magic_ring {{
                    position:fixed; z-index:199998; width:12px; height:12px;
                    border:2px solid {self.color}; border-radius:50%; pointer-events:none;
                    box-shadow:0 0 12px {self.color}, inset 0 0 8px #93c5fd;
                    animation:__demodsl_magic_ring .55s ease-out forwards;
                }}
                @keyframes __demodsl_magic_breathe {{
                    0%,100% {{ filter:brightness(1); }}
                    50% {{ filter:brightness(1.35); }}
                }}
                @keyframes __demodsl_magic_twinkle {{
                    0%,100% {{ opacity:.35; transform:scale(.55) rotate(0deg); }}
                    50% {{ opacity:1; transform:scale(1.15) rotate(45deg); }}
                }}
                @keyframes __demodsl_magic_trail {{
                    0% {{ opacity:.8; transform:translate(-50%,-50%) scale(1); }}
                    100% {{ opacity:0; transform:translate(-50%,-50%) scale(.12); }}
                }}
                @keyframes __demodsl_magic_burst {{
                    0% {{ opacity:1; transform:translate(-50%,-50%) scale(1); }}
                    100% {{ opacity:0; transform:translate(
                        calc(-50% + var(--dx)), calc(-50% + var(--dy))) scale(.15); }}
                }}
                @keyframes __demodsl_magic_ring {{
                    0% {{ opacity:1; transform:translate(-50%,-50%) scale(.4); }}
                    100% {{ opacity:0; transform:translate(-50%,-50%) scale(4.8); }}
                }}
            """
            magic_helpers = """
            var __magicTrailAt = 0;
            function __demodsl_magic_trail(x, y) {
                var now = performance.now();
                if (now - __magicTrailAt < 32) return;
                __magicTrailAt = now;
                var particle = document.createElement('i');
                particle.className = '__demodsl_magic_particle';
                particle.style.left = (x + (Math.random() - .5) * 10) + 'px';
                particle.style.top = (y + (Math.random() - .5) * 10) + 'px';
                particle.style.width = particle.style.height = (4 + Math.random() * 5) + 'px';
                document.body.appendChild(particle);
                setTimeout(() => particle.remove(), 700);
            }
            function __demodsl_magic_burst(x, y) {
                for (var i = 0; i < 10; i++) {
                    var particle = document.createElement('i');
                    var angle = (Math.PI * 2 * i / 10) + (Math.random() - .5) * .2;
                    var distance = 24 + Math.random() * 24;
                    particle.className = '__demodsl_magic_burst';
                    particle.style.left = x + 'px';
                    particle.style.top = y + 'px';
                    particle.style.setProperty('--dx', Math.cos(angle) * distance + 'px');
                    particle.style.setProperty('--dy', Math.sin(angle) * distance + 'px');
                    document.body.appendChild(particle);
                    setTimeout(() => particle.remove(), 650);
                }
            }
            """
            magic_frame_js = "__demodsl_magic_trail(frameX, frameY);"
            magic_target_js = "__demodsl_magic_trail(x, y);"
        else:  # dot
            cursor_css = (
                f"width:{self.size}px; height:{self.size}px; "
                f"background:{self.color}; border-radius:50%; "
                f"box-shadow: 0 0 6px {self.color}80, 0 0 12px {self.color}40;"
            )

        click_ripple_js = ""
        if self.style == "magic" and self.click_effect == "ripple":
            click_ripple_js = """
                const rect = el.getBoundingClientRect();
                const cx = rect.left + rect.width / 2;
                const cy = rect.top + rect.height / 2;
                const ring = document.createElement('i');
                ring.className = '__demodsl_magic_ring';
                ring.style.left = cx + 'px';
                ring.style.top = cy + 'px';
                document.body.appendChild(ring);
                __demodsl_magic_burst(cx, cy);
                el.animate(
                    [
                        { transform:'translate(-50%,-50%) scale(1)' },
                        { transform:'translate(-50%,-50%) scale(.72)', offset:.3 },
                        { transform:'translate(-50%,-50%) scale(1.18)', offset:.65 },
                        { transform:'translate(-50%,-50%) scale(1)' },
                    ],
                    { duration:420, easing:'cubic-bezier(.2,.8,.2,1)' }
                );
                setTimeout(() => ring.remove(), 650);
            """
        elif self.click_effect == "ripple":
            click_ripple_js = f"""
                const rect = el.getBoundingClientRect();
                const cx = rect.left + rect.width / 2;
                const cy = rect.top + rect.height / 2;
                const ripple = document.createElement('div');
                ripple.style.cssText = `
                    position:fixed; z-index:199998; pointer-events:none;
                    left:${{cx}}px; top:${{cy}}px;
                    width:0; height:0; border-radius:50%;
                    border:2px solid {self.color};
                    transform:translate(-50%,-50%);
                    animation: __demodsl_click_ripple 0.5s ease-out forwards;
                `;
                document.body.appendChild(ripple);
                setTimeout(() => ripple.remove(), 600);
            """
        elif self.click_effect == "pulse":
            click_ripple_js = """
                el.style.transform = 'translate(-50%,-50%) scale(1.8)';
                setTimeout(() => { el.style.transform = 'translate(-50%,-50%) scale(1)'; }, 200);
            """

        transition_css = (
            ""
            if self.bezier
            else f"transition: left {self.smooth}s ease-out, top {self.smooth}s ease-out;"
        )

        bezier_helpers = ""
        bezier_move = ""
        linear_move = ""
        if self.bezier:
            bezier_helpers = """
            function __cbez(t, p0, p1, p2, p3) {
                var u = 1 - t;
                return u*u*u*p0 + 3*u*u*t*p1 + 3*u*t*t*p2 + t*t*t*p3;
            }
            function __easeOut(t) { return 1 - Math.pow(1 - t, 3); }
            // A hand accelerates, then decelerates into the target; starting
            // at full speed (easeOut alone) reads as a teleport.
            function __easeHand(t) {
                return t < 0.5 ? 4*t*t*t : 1 - Math.pow(-2*t + 2, 3) / 2;
            }
            var __animId = 0;
            var __driftId = 0;
            """ + magic_helpers
            motor = self._motor
            travel_ease = "__easeHand" if self._human_motion else "__easeOut"
            bezier_move = f"""
                if (__finishMotion) __finishMotion();
                var __motionSettled = false;
                __motionPromise = new Promise(function(resolve) {{
                    __finishMotion = function() {{
                        if (__motionSettled) return;
                        __motionSettled = true;
                        resolve();
                    }};
                }});
                var OV_RATIO = {motor["overshoot_ratio"]};
                var OV_MAX = {motor["overshoot_max"]};
                var SETTLE = {motor["settle_ms"]};
                var DRIFT = {motor["drift_px"]};
                var DRIFT_T = {motor["drift_period_ms"]};
                var startX = parseFloat(el.style.left) || 0;
                var startY = parseFloat(el.style.top) || 0;
                __driftId++;  // any new move cancels the resting drift
                var dx = x - startX, dy = y - startY;
                var dist = Math.sqrt(dx*dx + dy*dy);
                if (dist < 1) {{
                    el.style.left = x+'px'; el.style.top = y+'px';
                    __finishMotion(); return;
                }}
                var offset = dist * 0.15 * (Math.random() > 0.5 ? 1 : -1);
                var nx = -dy / dist, ny = dx / dist;
                // Sail past the target along the travel direction, then correct:
                // a hand decelerates late, it does not stop on the pixel.
                var ov = Math.min(OV_MAX, dist * OV_RATIO);
                var aimX = x + (dx / dist) * ov + nx * ov * 0.3;
                var aimY = y + (dy / dist) * ov + ny * ov * 0.3;
                var cp1x = startX + dx*0.3 + nx*offset;
                var cp1y = startY + dy*0.3 + ny*offset;
                var cp2x = startX + dx*0.7 + nx*offset*0.5;
                var cp2y = startY + dy*0.7 + ny*offset*0.5;
                var dur = {self.smooth} * 1000;
                var start = performance.now();
                var myId = ++__animId;

                function rest() {{
                    __finishMotion();
                    if (DRIFT <= 0) return;
                    var driftMine = ++__driftId;
                    var t0 = performance.now();
                    var ph = Math.random() * 6.28;
                    function tick(now) {{
                        if (driftMine !== __driftId || myId !== __animId) return;
                        var u = (now - t0) / DRIFT_T;
                        el.style.left = (x + Math.sin(u * 2.0 + ph) * DRIFT) + 'px';
                        el.style.top  = (y + Math.sin(u * 1.3 + ph * 1.7) * DRIFT * 0.7) + 'px';
                        requestAnimationFrame(tick);
                    }}
                    requestAnimationFrame(tick);
                }}

                function settle() {{
                    if (SETTLE <= 0 || ov <= 0) {{
                        el.style.left = x+'px'; el.style.top = y+'px'; rest(); return;
                    }}
                    var s0 = performance.now();
                    var fromX = parseFloat(el.style.left) || x;
                    var fromY = parseFloat(el.style.top) || y;
                    function back(now) {{
                        if (myId !== __animId) return;
                        var t = Math.min((now - s0) / SETTLE, 1);
                        var et = __easeOut(t);
                        el.style.left = (fromX + (x - fromX) * et) + 'px';
                        el.style.top  = (fromY + (y - fromY) * et) + 'px';
                        if (t < 1) requestAnimationFrame(back); else rest();
                    }}
                    requestAnimationFrame(back);
                }}

                function frame(now) {{
                    if (myId !== __animId) return;
                    var t = Math.min((now - start) / dur, 1);
                    var et = {travel_ease}(t);
                    var frameX = __cbez(et, startX, cp1x, cp2x, aimX);
                    var frameY = __cbez(et, startY, cp1y, cp2y, aimY);
                    el.style.left = frameX + 'px';
                    el.style.top  = frameY + 'px';
                    {magic_frame_js}
                    if (t < 1) requestAnimationFrame(frame); else settle();
                }}
                requestAnimationFrame(frame);
                return;
            """
        else:
            linear_move = f"""
                if (__finishMotion) __finishMotion();
                var __motionSettled = false;
                __motionPromise = new Promise(function(resolve) {{
                    __finishMotion = function() {{
                        if (__motionSettled) return;
                        __motionSettled = true;
                        resolve();
                    }};
                    setTimeout(__finishMotion, {self.smooth * 1000 + 50});
                }});
            """

        self._script = f"""(() => {{
            // Clean up previous injection if any
            document.getElementById('__demodsl_cursor')?.remove();
            document.getElementById('__demodsl_cursor_style')?.remove();
            const style = document.createElement('style');
            style.id = '__demodsl_cursor_style';
            style.textContent = `
                @keyframes __demodsl_click_ripple {{
                    0%   {{ width:0; height:0; opacity:1; }}
                    100% {{ width:60px; height:60px; opacity:0; }}
                }}
                {magic_style_css}
            `;
            document.head.appendChild(style);

            const el = document.createElement('div');
            el.id = '__demodsl_cursor';
            el.dataset.style = '{self.style}';
            el.style.cssText = `
                position:fixed; z-index:199999; pointer-events:none;
                {cursor_css}
                left:50%; top:50%;
                transform:translate(-50%,-50%);
                {transition_css}
            `;
            document.body.appendChild(el);

            var __motionPromise = Promise.resolve();
            var __finishMotion = null;
            {bezier_helpers}
            {magic_helpers if not self.bezier else ""}

            window.__demodsl_cursor_move = function(x, y) {{
                {bezier_move}
                {linear_move}
                {magic_target_js}
                el.style.left = x + 'px';
                el.style.top  = y + 'px';
            }};

            window.__demodsl_cursor_wait = function() {{
                return __motionPromise;
            }};

            window.__demodsl_cursor_click = function() {{
                {click_ripple_js}
            }};
        }})()"""
        return self._script

    def _ensure_injected(self, evaluate_js: Any, helper: str) -> None:
        """Re-inject the overlay if the page lost the helper functions.

        A navigation or SPA re-render wipes ``window``, so a helper injected
        earlier may simply be gone.  Re-injecting is best-effort: a cosmetic
        overlay must never abort the render.
        """
        try:
            present = evaluate_js(f"typeof window.{helper} === 'function'")
        except Exception as exc:
            logger.debug("Cursor helper probe failed (%s)", exc)
            return
        if present:
            return
        logger.debug("Cursor helper %s missing — re-injecting overlay", helper)
        try:
            evaluate_js(self._script or self._build_script())
        except Exception as exc:
            logger.warning("Cursor overlay re-injection failed (non-fatal): %s", exc)

    def move_to(self, evaluate_js: Any, x: float, y: float) -> None:
        """Animate the cursor to coordinates (x, y) and wait for the transition."""
        if not self.visible:
            return
        self._ensure_injected(evaluate_js, "__demodsl_cursor_move")
        try:
            # Wrapped in an IIFE: Playwright evaluates a bare string as an
            # *expression*, so a top-level `if` statement would be a syntax error.
            evaluate_js(
                "(() => { if (typeof window.__demodsl_cursor_move !== 'function') return; "
                f"window.__demodsl_cursor_move({x}, {y}); "
                "if (typeof window.__demodsl_cursor_wait === 'function') "
                "return window.__demodsl_cursor_wait(); })()"
            )
        except Exception as exc:
            logger.warning("Cursor move skipped (non-fatal): %s", exc)

    def trigger_click(self, evaluate_js: Any) -> None:
        """Play the click visual effect at the cursor's current position."""
        if not self.visible or self.click_effect == "none":
            return
        self._ensure_injected(evaluate_js, "__demodsl_cursor_click")
        try:
            evaluate_js(
                "(() => { if (typeof window.__demodsl_cursor_click === 'function') "
                "window.__demodsl_cursor_click(); })()"
            )
        except Exception as exc:
            logger.warning("Cursor click effect skipped (non-fatal): %s", exc)
        time.sleep(0.35)
