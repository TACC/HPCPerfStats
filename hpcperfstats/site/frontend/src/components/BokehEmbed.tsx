"use client";

/**
 * Trust boundary: plot json_item payloads are structural-validated (parseBokehJsonItem) before
 * Bokeh.embed, not HTML-sanitized. Treat as trusted server content over HTTPS with session auth;
 * pub plots are anonymous read-only embeds from the same origin API.
 */

import { useEffect, useLayoutEffect, useRef, useState, useCallback } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { BokehEmbedProps } from "@/types/bokeh";
import { useSession } from "../session-context";
import {
  DEFAULT_INTERSECTION_ROOT_MARGIN,
  DEFAULT_INTERSECTION_THRESHOLD,
  BOKEH_EMBED_LOCK_SHARDS,
  defaultDeferEmbedUntilVisible,
  defaultEmbedSettleAfterIdleMs,
  bokehEmbedLockShard,
  delayMs,
  isVitestLike,
  LIST_EMBED_STAGGER_MS,
} from "../utils/bokeh-embed-defaults";
import { prepareBokehJsonItemForEmbed } from "../utils/remap-bokeh-json-item-ids";
import { yieldToMainThread } from "../utils/yield-main-thread";
import { parseBokehJsonItem } from "@/schemas/api/bokeh-json-item-schema";
import { waitForBokehEmbedDocumentIdle } from "../utils/bokeh-when-document-idle";
import { collectBokehCanvases } from "../utils/job-detail-print-snapshot";
import { ensureBokehLoaded } from "../bokehInit";

/** Bound wait after print one-shot layout before marking embed ready for capture. */
const PRINT_CAPTURE_CANVAS_WAIT_MS = 3000;

type WhenBokehReadyOptions = { signal?: AbortSignal };
type LayoutWaitOptions = { timeoutMs?: number; signal?: AbortSignal };
type LayoutWaitResult = { ok: boolean; reason?: "abort" | "timeout" | "no-el" };
type BokehIndexedView = {
  el?: Element;
  model?: {
    sizing_mode?: string;
    width_policy?: string;
    height_policy?: string;
  };
  remove?: () => void;
  request_render?: () => void;
};

/**
 * Poll until window.Bokeh is defined (Bokeh JS loaded), then resolve.
 * Pass `signal` (e.g. AbortController.signal) so unmount clears the interval and rejects with AbortError.
 */
function whenBokehReady(timeoutMs = 10000, options: WhenBokehReadyOptions = {}) {
  const { signal } = options;
  if (typeof window !== "undefined" && window.Bokeh) {
    return Promise.resolve();
  }
  return new Promise<void>((resolve, reject) => {
    let settled = false;
    let intervalId: ReturnType<typeof setInterval> | null = null;
    const finish = (fn: () => void) => {
      if (settled) return;
      settled = true;
      fn();
    };

    const onAbort = () => {
      if (intervalId !== null) {
        clearInterval(intervalId);
        intervalId = null;
      }
      finish(() => reject(new DOMException("Bokeh wait aborted", "AbortError")));
    };

    if (signal) {
      if (signal.aborted) {
        onAbort();
        return;
      }
      signal.addEventListener("abort", onAbort, { once: true });
    }

    const deadline = Date.now() + timeoutMs;
    intervalId = setInterval(() => {
      if (typeof window !== "undefined" && window.Bokeh) {
        if (intervalId !== null) {
          clearInterval(intervalId);
          intervalId = null;
        }
        finish(() => resolve());
        return;
      }
      if (Date.now() > deadline) {
        if (intervalId !== null) {
          clearInterval(intervalId);
          intervalId = null;
        }
        finish(() => reject(new Error("Bokeh JS did not load in time")));
      }
    }, 50);
  });
}

const bokehEmbedChains: Promise<void>[] = Array.from(
  { length: BOKEH_EMBED_LOCK_SHARDS },
  () => Promise.resolve(),
);

/**
 * Run one Bokeh embed pipeline after any in-flight pipeline on the same lock shard finishes.
 *
 * BokehJS can throw when layout runs too early, for example ``CanvasPanelView``
 * reading ``bbox.is_valid`` before ``bbox`` exists, or Bokeh 3.9 ``AxisView``
 * reading ``range.is_valid`` when ``ranges`` are not wired yet after a forced
 * ``resize``. Mitigations: serialize ``embed_item`` per shard, wait for a
 * non-zero layout box before embed, wait for ``Document`` idle after
 * ``embed_item`` resolves, and defer synthetic ``resize`` (see
 * ``maximizeEmbeddedPlot``).
 */
function withBokehEmbedLock(embedId: string, run: () => void | Promise<void>) {
  const shard = bokehEmbedLockShard(embedId);
  const next = bokehEmbedChains[shard].then(
    () => Promise.resolve().then(run),
    () => Promise.resolve().then(run),
  );
  bokehEmbedChains[shard] = next.then(
    () => undefined,
    () => undefined,
  );
  return next;
}

/** Bokeh 3.9 sometimes leaves categorical/linear figures unpainted until a resize/layout pass. */
function scheduleBokehLayoutReflow() {
  if (typeof window === "undefined") return;
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      window.dispatchEvent(new Event("resize"));
      window.setTimeout(() => window.dispatchEvent(new Event("resize")), 72);
    });
  });
}

function isEmbedTargetRenderable(el: HTMLElement | null) {
  if (!el?.isConnected) return false;
  if (isVitestLike()) {
    return true;
  }
  return el.offsetWidth > 0 && el.offsetHeight > 0;
}

function disposeBokehViewsForTarget(targetEl: HTMLElement | null) {
  if (!targetEl || !window.Bokeh?.index) return;
  Object.values(window.Bokeh.index as Record<string, BokehIndexedView>).forEach((view) => {
    try {
      if (!view?.el || !targetEl.contains(view.el)) return;
      if (typeof view.remove === "function") view.remove();
    } catch {
      // Best-effort teardown for stale embedded roots.
    }
  });
}

function targetHasNonZeroBokehCanvas(targetId: string): boolean {
  const el = typeof document !== "undefined" ? document.getElementById(targetId) : null;
  if (!el) return false;
  return collectBokehCanvases(el).some((c) => c.width > 0 && c.height > 0);
}

/**
 * Poll until the embed target has a non-zero shadow canvas (print capture gate).
 * Resolves false on abort/timeout without throwing.
 */
function waitForNonZeroBokehCanvas(
  targetId: string,
  timeoutMs: number,
  signal?: AbortSignal,
): Promise<boolean> {
  if (isVitestLike()) {
    return Promise.resolve(true);
  }
  if (targetHasNonZeroBokehCanvas(targetId)) {
    return Promise.resolve(true);
  }
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve) => {
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      if (timer !== undefined) clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      resolve(ok);
    };
    const onAbort = () => finish(false);
    if (signal) {
      if (signal.aborted) {
        finish(false);
        return;
      }
      signal.addEventListener("abort", onAbort, { once: true });
    }
    const poll = () => {
      if (signal?.aborted) {
        finish(false);
        return;
      }
      if (targetHasNonZeroBokehCanvas(targetId)) {
        finish(true);
        return;
      }
      if (Date.now() >= deadline) {
        finish(false);
        return;
      }
      timer = setTimeout(poll, 40);
    };
    poll();
  });
}

/**
 * Bokeh measures the embed target's box; if it or an ancestor is not laid out
 * (e.g. HTML `hidden` / `display:none`), width and height are 0 and embed_item
 * can throw inside CanvasPanelView (`bbox` undefined -> `is_valid` access).
 */
function waitForNonZeroLayout(el: HTMLElement | null, options: LayoutWaitOptions = {}) {
  const { timeoutMs = 15000, signal } = options;
  if (!el) {
    return Promise.resolve({ ok: false, reason: "no-el" } satisfies LayoutWaitResult);
  }
  if (isVitestLike()) {
    return Promise.resolve({ ok: true } satisfies LayoutWaitResult);
  }

  const hasSize = () => el.offsetWidth > 0 && el.offsetHeight > 0;
  if (hasSize()) {
    return Promise.resolve({ ok: true } satisfies LayoutWaitResult);
  }

  return new Promise<LayoutWaitResult>((resolve) => {
    let settled = false;
    const finish = (out: LayoutWaitResult) => {
      if (settled) return;
      settled = true;
      clearTimeout(tid);
      ro.disconnect();
      if (signal) {
        signal.removeEventListener("abort", onAbort);
      }
      resolve(out);
    };

    const onAbort = () => finish({ ok: false, reason: "abort" });
    if (signal) {
      if (signal.aborted) {
        finish({ ok: false, reason: "abort" });
        return;
      }
      signal.addEventListener("abort", onAbort, { once: true });
    }

    const ro = new ResizeObserver(() => {
      if (hasSize()) finish({ ok: true });
    });
    ro.observe(el);

    const tid = setTimeout(() => finish({ ok: false, reason: "timeout" }), timeoutMs);
  });
}

type MaximizeEmbeddedPlotOptions = {
  /** When false, skip synthetic window.resize (previewMode one-shot layout). */
  broadcastResize?: boolean;
};

/** `stretch_width` mode fills width with intrinsic height (scrollable zoom). */
function maximizeEmbeddedPlot(
  targetId: string,
  mode: "stretch_both" | "stretch_width" = "stretch_both",
  options: MaximizeEmbeddedPlotOptions = {},
) {
  const { broadcastResize = true } = options;
  const targetEl =
    typeof document !== "undefined" ? document.getElementById(targetId) : null;
  if (!targetEl) return;

  const widthOnly = mode === "stretch_width";

  const forceFillBokehDom = () => {
    const els = targetEl.querySelectorAll(
      ".bk-root, .bk, .bk-layout-box, .bk-plot-layout, .bk-canvas-events, canvas",
    );
    els.forEach((node) => {
      const el = node as HTMLElement;
      el.style.setProperty("width", "100%", "important");
      if (widthOnly) {
        el.style.removeProperty("height");
      } else {
        el.style.setProperty("height", "100%", "important");
      }
      el.style.setProperty("max-width", "none", "important");
    });
  };

  const rootEl = targetEl.querySelector(".bk-root") as HTMLElement | null;
  if (rootEl) {
    rootEl.style.width = "100%";
    if (widthOnly) {
      rootEl.style.height = "auto";
    } else {
      rootEl.style.height = "100%";
    }
    rootEl.style.maxWidth = "none";
  }

  try {
    const index = (window.Bokeh?.index || {}) as Record<string, BokehIndexedView>;
    Object.values(index).forEach((view) => {
      if (!view?.el || !targetEl.contains(view.el) || !view?.model) return;
      view.model.sizing_mode = widthOnly ? "stretch_width" : "stretch_both";
      view.model.width_policy = "max";
      view.model.height_policy = widthOnly ? "auto" : "max";
      if (typeof view.request_render === "function") view.request_render();
    });
  } catch {
    // Best-effort sizing only.
  }

  let attempts = 0;
  const maxAttempts = 8;
  const repaint = () => {
    forceFillBokehDom();
    attempts += 1;
    if (attempts < maxAttempts) {
      window.setTimeout(repaint, 40);
    }
  };
  forceFillBokehDom();
  window.setTimeout(repaint, 0);

  if (broadcastResize && typeof window !== "undefined") {
    // Defer past layout: an immediate resize can run Bokeh measure before nested
    // Figure/Axis views finish building (Bokeh 3.9 -> `is_valid` on undefined ranges).
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        window.dispatchEvent(new Event("resize"));
      });
    });
  }
}

const PLACEHOLDER_CLASS =
  "bokeh-plot-unavailable flex min-h-[120px] flex-col items-center justify-center rounded border border-dashed border-border bg-muted p-3 text-center text-foreground";

/**
 * Bokeh measures the target element during embed_item. If the plot div uses
 * display:none, layout width/height are zero and the canvas often stays blank.
 * Keep the target in normal flow and cover it with this overlay until ready.
 */
const PLACEHOLDER_OVERLAY_CLASS = cn(
  PLACEHOLDER_CLASS,
  "absolute inset-0 z-[1] box-border min-h-full",
);

/** Min height for the Bokeh root while embedding; avoids zero-size layout. */
const BOKEH_EMBED_MIN_HEIGHT_PX = 280;

/**
 * Injects Bokeh plot from API.
 * Accepts only Bokeh `json_item` payloads to avoid executing untrusted HTML/JS.
 * Shows an explicit unavailable status plus "Data not available." when there is no data or
 * when the plot fails to load (text status, not color alone).
 * @param maximizeInContainer true = fill container; "width" = stretch width, natural height (zoom scroll)
 * @param embedMinHeightPx Min height for the plot slot while loading; use the thumbnail box height for job-list thumbs so Bokeh measures a box that matches the visible clip.
 * @param deferEmbedUntilVisible Wait for the wrapper to intersect the viewport before starting embed (production default). Vitest omits this unless explicitly set to true (for IO mocks).
 * @param intersectionRootMargin Passed to IntersectionObserver.
 * @param intersectionThreshold Passed to IntersectionObserver.
 * @param embedSettleAfterIdleMs After Bokeh document idle, delay this many ms before releasing the embed lock shard.
 * @param previewMode List/dashboard preview: pointer-events none on plot root; skip global resize reflow and continuous maximize-on-resize.
 * @param printCaptureLayout Job Detail print: with previewMode, one-shot maximize+resize and wait for canvases before ready (no continuous resize listener).
 */
export default function BokehEmbed({
  item,
  id = "bokeh-embed",
  plotName,
  unavailableReason,
  onPlotReadyChange,
  fillHeight = false,
  maximizeInContainer = false,
  isLoadingExternal = false,
  wrapperClassName = "",
  embedAriaLabel,
  ariaDescribedBy,
  embedMinHeightPx = BOKEH_EMBED_MIN_HEIGHT_PX,
  deferEmbedUntilVisible,
  intersectionRootMargin = DEFAULT_INTERSECTION_ROOT_MARGIN,
  intersectionThreshold = DEFAULT_INTERSECTION_THRESHOLD,
  embedSettleAfterIdleMs,
  embedAllowed = true,
  embedStaggerIndex = 0,
  previewMode = false,
  printCaptureLayout = false,
}: BokehEmbedProps) {
  const session = useSession();
  const canViewErrorDetails = !!session?.is_staff;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const userSetDefer = deferEmbedUntilVisible !== undefined;
  const effectiveDefer =
    deferEmbedUntilVisible !== undefined ? deferEmbedUntilVisible : defaultDeferEmbedUntilVisible();
  const useViewportGate = effectiveDefer && !(isVitestLike() && !userSetDefer);
  const effectiveSettleMs =
    embedSettleAfterIdleMs !== undefined
      ? embedSettleAfterIdleMs
      : defaultEmbedSettleAfterIdleMs();
  const embedStaggerMs = embedStaggerIndex * LIST_EMBED_STAGGER_MS;
  const [viewportAllowsEmbed, setViewportAllowsEmbed] = useState(false);
  const [plotReady, setPlotReady] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [failureReason, setFailureReason] = useState<string | null>(null);
  const [errorDetailsOpen, setErrorDetailsOpen] = useState(false);
  const [copyStatus, setCopyStatus] = useState("");
  const errorDetailsPanelId = `${id}-plot-error-details`;
  // Keep callback identity out of remount/embed effect deps; parents often pass
  // inline onPlotReadyChange that setState on ready and would otherwise loop
  // dispose -> re-embed_item (Job Detail flicker).
  const onPlotReadyChangeRef = useRef(onPlotReadyChange);
  onPlotReadyChangeRef.current = onPlotReadyChange;
  const failEmbed = useCallback((reason: string) => {
    setFailureReason(reason);
    setLoadFailed(true);
    onPlotReadyChangeRef.current?.(false);
  }, []);

  const hasData = !!item;
  const showPlaceholder = !hasData || !plotReady || loadFailed;

  const maximizeMode =
    maximizeInContainer === "width"
      ? "stretch_width"
      : maximizeInContainer === true
        ? "stretch_both"
        : null;

  // Reset failure/ready when item/id changes, and when leaving/entering print
  // preview so a zero-size print failure cannot stick after afterprint.
  useEffect(() => {
    setPlotReady(false);
    setLoadFailed(false);
    setFailureReason(null);
    setErrorDetailsOpen(false);
    setCopyStatus("");
    onPlotReadyChangeRef.current?.(false);
  }, [item, id, previewMode, printCaptureLayout]);

  useLayoutEffect(() => {
    if (!item) {
      setViewportAllowsEmbed(false);
      return;
    }
    if (!useViewportGate) {
      setViewportAllowsEmbed(true);
      return;
    }
    setViewportAllowsEmbed(false);
    const el = containerRef.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      setViewportAllowsEmbed(true);
      return;
    }
    const io = new IntersectionObserver(
      (entries) => {
        const entry = entries[0];
        if (entry?.isIntersecting) {
          setViewportAllowsEmbed(true);
        }
      },
      { root: null, rootMargin: intersectionRootMargin, threshold: intersectionThreshold },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [item, id, useViewportGate, intersectionRootMargin, intersectionThreshold]);

  useEffect(() => {
    if (!item || !viewportAllowsEmbed || !embedAllowed) return;
    if (!parseBokehJsonItem(item)) {
      failEmbed("Plot payload was invalid; data is unavailable.");
      return;
    }

    let cancelled = false;
    const bokehWait = new AbortController();
    let staggerTimer: ReturnType<typeof setTimeout> | undefined;

    const runEmbed = () => {
      if (cancelled) return;
      withBokehEmbedLock(id, () => {
      if (cancelled) return;
      return ensureBokehLoaded()
        .then(() => whenBokehReady(10000, { signal: bokehWait.signal }))
        .then(() => {
          if (cancelled || !containerRef.current) return;
          const el = document.getElementById(id);
          const embedItem = window.Bokeh?.embed?.embed_item;
          if (!el || !embedItem) {
            if (!cancelled) failEmbed("Bokeh embed target or embed_item not available");
            return;
          }
          return waitForNonZeroLayout(el, {
            timeoutMs: 15000,
            signal: bokehWait.signal,
          }).then((layout) => {
            if (cancelled || !containerRef.current) return;
            if (!layout.ok) {
              if (layout.reason === "abort") return;
              failEmbed(
                layout.reason === "timeout"
                  ? "Chart container stayed at zero size (try showing the charts panel)."
                  : "Chart embed target is missing from the page.",
              );
              return;
            }
            try {
              // Re-embedding into the same target (e.g., normal -> zoom item swap)
              // can otherwise leave duplicate Bokeh roots in the container.
              if (!isEmbedTargetRenderable(el)) {
                failEmbed("Chart container is detached or hidden before embed.");
                return;
              }
              disposeBokehViewsForTarget(el);
              el.innerHTML = "";
              // Yield so Close / Links / sort stay interactive during enlarge clone+embed.
              return yieldToMainThread().then(() => {
                if (cancelled || !containerRef.current) return;
                if (!isEmbedTargetRenderable(el)) {
                  failEmbed("Chart container changed before embed.");
                  return;
                }
                const embedPayload = prepareBokehJsonItemForEmbed(item, {
                  stripHelpMarkers: Boolean(printCaptureLayout),
                });
                const embedResult = embedItem(embedPayload, id);
                return Promise.resolve(embedResult)
                  .then((views) => waitForBokehEmbedDocumentIdle(views))
                  .then(() => delayMs(effectiveSettleMs))
                  .then(() => {
                    if (cancelled) return;
                    if (!isEmbedTargetRenderable(el)) {
                      failEmbed("Chart container changed before render completed.");
                      return;
                    }
                    function markPlotReady() {
                      if (cancelled) return;
                      if (!isEmbedTargetRenderable(el)) {
                        failEmbed("Chart container changed before render completed.");
                        return;
                      }
                      const oneShotPrintLayout = previewMode && printCaptureLayout;
                      if (!previewMode) {
                        scheduleBokehLayoutReflow();
                      }
                      if (maximizeMode) {
                        // Print: one-shot resize so stretch_width gridplots paint;
                        // thumbs keep broadcastResize false (OOM guard).
                        maximizeEmbeddedPlot(id, maximizeMode, {
                          broadcastResize: !previewMode || oneShotPrintLayout,
                        });
                      } else if (oneShotPrintLayout && typeof window !== "undefined") {
                        // Fixed-size pies still need a resize pass for legend/label text.
                        requestAnimationFrame(() => {
                          requestAnimationFrame(() => {
                            window.dispatchEvent(new Event("resize"));
                          });
                        });
                      }
                      const finishReady = () => {
                        if (cancelled) return;
                        setPlotReady(true);
                        onPlotReadyChangeRef.current?.(true);
                      };
                      if (oneShotPrintLayout) {
                        void waitForNonZeroBokehCanvas(
                          id,
                          PRINT_CAPTURE_CANVAS_WAIT_MS,
                          bokehWait.signal,
                        ).then(() => {
                          // Timeout still marks ready; finishPrintPrep canvas wait is backup.
                          finishReady();
                        });
                        return;
                      }
                      finishReady();
                    }
                    if (typeof requestAnimationFrame === "function") {
                      requestAnimationFrame(() => requestAnimationFrame(markPlotReady));
                    } else {
                      markPlotReady();
                    }
                  })
                  .catch((err: unknown) => {
                    if (cancelled) return;
                    const message =
                      err instanceof Error ? err.message : "Embed failed";
                    failEmbed(message);
                  });
              });
            } catch (err) {
              console.warn("Bokeh embed_item failed:", err);
              if (!cancelled) {
                const message =
                  err instanceof Error ? err.message : "Embed failed";
                failEmbed(message);
              }
            }
          });
        })
        .catch((err) => {
          if (cancelled || err?.name === "AbortError") return;
          failEmbed(err?.message || "Bokeh JS did not load in time");
        });
    });
    };

    if (embedStaggerMs > 0) {
      staggerTimer = setTimeout(runEmbed, embedStaggerMs);
    } else {
      runEmbed();
    }

    return () => {
      cancelled = true;
      if (staggerTimer !== undefined) {
        clearTimeout(staggerTimer);
      }
      bokehWait.abort();
      const el = typeof document !== "undefined" ? document.getElementById(id) : null;
      disposeBokehViewsForTarget(el);
    };
  }, [
    item,
    id,
    maximizeMode,
    viewportAllowsEmbed,
    effectiveSettleMs,
    embedAllowed,
    embedStaggerMs,
    previewMode,
    printCaptureLayout,
    failEmbed,
  ]);

  useEffect(() => {
    if (embedAllowed) return;
    setPlotReady(false);
    setLoadFailed(false);
    setFailureReason(null);
    setErrorDetailsOpen(false);
    onPlotReadyChangeRef.current?.(false);
  }, [embedAllowed]);

  useEffect(() => {
    if (!plotReady || !maximizeMode || previewMode) return;
    function onResize() {
      const el = typeof document !== "undefined" ? document.getElementById(id) : null;
      if (!isEmbedTargetRenderable(el) || !maximizeMode) return;
      maximizeEmbeddedPlot(id, maximizeMode);
    }
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [plotReady, maximizeMode, previewMode, id]);

  useEffect(() => {
    if (!errorDetailsOpen) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setErrorDetailsOpen(false);
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [errorDetailsOpen]);

  const detailsMessage = loadFailed ? failureReason : unavailableReason;
  const isLoading = !!isLoadingExternal || (hasData && !plotReady && !loadFailed);
  const isUnavailable = !isLoading && showPlaceholder;
  // `data-plot-state` on the wrapper: the smoke harness waits for it to leave `loading`.
  const plotState = isLoading
    ? "loading"
    : loadFailed
      ? "error"
      : isUnavailable
        ? "unavailable"
        : "rendered";
  let message;
  if (isLoading) {
    message = plotName ? `Loading ${plotName}…` : "Loading plot…";
  } else if (loadFailed && failureReason) {
    message = failureReason;
  } else if (isUnavailable && unavailableReason) {
    message = "Unavailable — Data not available.";
  } else if (isUnavailable) {
    message = "Unavailable — Data not available.";
  } else {
    message = "Unavailable — Data not available.";
  }
  const handleCopyDetails = async () => {
    if (!detailsMessage) return;
    try {
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(detailsMessage);
        setCopyStatus("Copied");
      } else {
        setCopyStatus("Clipboard unavailable");
      }
    } catch {
      setCopyStatus("Copy failed");
    }
  };
  const renderPlaceholder = (className: string) => (
    <div
      className={className}
      aria-live="polite"
      role="status"
    >
      <span data-testid="plot-status-message">{message}</span>
      {isUnavailable && detailsMessage && canViewErrorDetails && detailsMessage !== message ? (
        <div className="bokeh-plot-error-detail-controls mt-2 flex w-full flex-col items-center gap-2">
          <Button
            type="button"
            variant="link"
            size="sm"
            className="h-auto p-0"
            aria-expanded={errorDetailsOpen}
            aria-controls={errorDetailsPanelId}
            onClick={() => setErrorDetailsOpen((o) => !o)}
          >
            {errorDetailsOpen ? "Hide plot error details" : "Show plot error details"}
          </Button>
          {errorDetailsOpen ? (
            <div
              id={errorDetailsPanelId}
              role="region"
              aria-label="Plot error details"
              data-testid="plot-unavailable-reason"
              className={cn(
                "bokeh-plot-error-detail-panel w-full max-w-[520px] rounded-md border border-border bg-background p-2 text-left text-sm text-foreground",
              )}
              style={{
                whiteSpace: "normal",
                wordBreak: "break-word",
              }}
            >
              {detailsMessage}
            </div>
          ) : null}
          <div className="inline-flex flex-wrap items-center justify-center gap-2">
            <Button type="button" variant="outline" size="sm" onClick={handleCopyDetails}>
              Copy error detail
            </Button>
            {copyStatus ? (
              <span className="text-sm" aria-live="polite">
                {copyStatus}
              </span>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );

  const placeholder = renderPlaceholder(PLACEHOLDER_CLASS);
  const placeholderOverlay = renderPlaceholder(PLACEHOLDER_OVERLAY_CLASS);

  const plotTargetLayoutStyle = hasData
    ? {
        display: "block",
        width: "100%",
        height: fillHeight ? "100%" : undefined,
        minHeight: showPlaceholder ? embedMinHeightPx : undefined,
      }
    : {};

  const wrapperClass = cn(
    "bokeh-embed-wrapper max-md:max-w-full max-md:overflow-x-auto max-md:[-webkit-overflow-scrolling:touch]",
    wrapperClassName && String(wrapperClassName).trim(),
  );

  const regionLabel =
    embedAriaLabel ??
    (previewMode
      ? plotName
        ? `Chart preview: ${plotName}`
        : "Chart preview"
      : plotName
        ? `Interactive chart: ${plotName}`
        : "Interactive chart");
  const describedBy =
    ariaDescribedBy && String(ariaDescribedBy).trim()
      ? String(ariaDescribedBy).trim()
      : undefined;

  if (item) {
    const overlayActive = hasData && showPlaceholder;
    return (
      <div
        ref={containerRef}
        className={wrapperClass}
        role="region"
        aria-label={regionLabel}
        aria-describedby={describedBy}
        data-plot-state={plotState}
        style={{
          position: "relative",
          height: fillHeight ? "100%" : undefined,
          minHeight: overlayActive ? embedMinHeightPx : undefined,
        }}
      >
        {overlayActive ? placeholderOverlay : null}
        <div
          id={id}
          className={cn(
            "bokeh-embed max-md:max-w-full max-md:[&_.bk-root]:max-w-full! max-md:[&_canvas]:max-w-full! max-md:[&_svg]:max-w-full!",
            previewMode && "pointer-events-none",
          )}
          data-bokeh-preview={previewMode ? "true" : undefined}
          style={plotTargetLayoutStyle}
        />
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      className={wrapperClass}
      role="region"
      aria-label={regionLabel}
      aria-describedby={describedBy}
      data-plot-state={plotState}
    >
      {placeholder}
    </div>
  );
}
