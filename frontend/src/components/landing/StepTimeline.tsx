"use client";

import { type KeyboardEvent, useRef, useState } from "react";

import trialSteps from "@/lib/trialSteps.generated.json";
import { cn } from "@/lib/utils";

const STEPS = trialSteps.steps;
const PANEL_ID = "landing-step-panel";

// The 11 hearing steps: titles from the state machine, notes from trial_procedure_notes.py, both
// exported to trialSteps.generated.json (backend/app/services/trial_steps_export.py; a backend test
// keeps the copy current). Step 1 is chosen on load so the note panel is never empty; hover, focus,
// tap or the arrow keys choose another. Desktop: one row of steps; phone: a vertical list. Both
// share one panel under the steps, sized to the longest note so switching steps never moves the
// page.
export function StepTimeline() {
  const [active, setActive] = useState(1);
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  const panelRef = useRef<HTMLDivElement>(null);
  const activeStep = STEPS.find((step) => step.step === active) ?? STEPS[0];

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number): void {
    const delta = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
    const target = event.key === "Home" ? 0 : event.key === "End" ? STEPS.length - 1 : delta !== 0 ? index + delta : null;
    if (target === null || target < 0 || target >= STEPS.length) {
      return;
    }
    event.preventDefault();
    // Focus selects the step (onFocus), as a hover or a tap does.
    buttons.current[target]?.focus();
  }

  // Phone: the panel sits under the vertical list; bring it into view after a tap when it is not.
  function revealPanel(): void {
    const panel = panelRef.current;
    if (panel === null || window.matchMedia("(min-width: 1024px)").matches) {
      return;
    }
    const box = panel.getBoundingClientRect();
    if (box.top < 0 || box.bottom > window.innerHeight) {
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  return (
    <div data-testid="landing-timeline">
      <p className="mb-4 text-xs text-muted-foreground" id="landing-step-hint">
        Chọn một bước để xem chú giải
      </p>
      <ol className="flex flex-col lg:grid lg:grid-cols-11 lg:gap-0" aria-describedby="landing-step-hint">
        {STEPS.map((step, index) => {
          const selected = step.step === active;
          return (
            <li key={step.step} className="relative lg:flex lg:flex-col lg:items-center">
              {/* Connecting rule: vertical on the phone list, horizontal on desktop. */}
              <span
                aria-hidden="true"
                className={cn(
                  "absolute bg-rule",
                  "left-[15px] top-0 h-full w-px lg:left-0 lg:top-[15px] lg:h-px lg:w-full",
                  step.step === 1 && "top-4 lg:left-1/2 lg:top-[15px] lg:w-1/2",
                  step.step === STEPS.length && "h-4 lg:h-px lg:w-1/2"
                )}
              />
              <button
                ref={(element) => {
                  buttons.current[index] = element;
                }}
                type="button"
                data-testid={`landing-step-${step.step}`}
                aria-current={selected ? "step" : undefined}
                aria-controls={PANEL_ID}
                // One accessible name with a space between number and title: the two spans sit in a
                // flex box, which drops whitespace between its items, so the text alone would read "1Thư ký…".
                aria-label={`Bước ${step.step}: ${step.title}`}
                tabIndex={selected ? 0 : -1}
                onMouseEnter={() => setActive(step.step)}
                onFocus={() => setActive(step.step)}
                onClick={() => {
                  setActive(step.step);
                  revealPanel();
                }}
                onKeyDown={(event) => handleKeyDown(event, index)}
                className="group relative flex w-full items-start gap-3 py-2 text-left focus-visible:outline-none lg:flex-col lg:items-center lg:gap-2 lg:px-1 lg:py-0 lg:text-center"
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    "relative z-[1] flex h-8 w-8 shrink-0 items-center justify-center rounded-full border font-serif text-sm transition-colors group-focus-visible:ring-2 group-focus-visible:ring-ring group-focus-visible:ring-offset-2 group-focus-visible:ring-offset-background",
                    selected ? "border-primary bg-primary text-primary-foreground" : "border-rule bg-background text-rubric group-hover:border-primary"
                  )}
                >
                  {step.step}
                </span>
                <span
                  aria-hidden="true"
                  className={cn(
                    "pt-1.5 text-sm leading-snug lg:pt-0 lg:text-xs",
                    selected ? "font-semibold text-primary underline decoration-primary underline-offset-4" : "text-foreground"
                  )}
                >
                  {step.title}
                </span>
              </button>
            </li>
          );
        })}
      </ol>

      {/* One panel for every width. All notes are stacked in the same grid cell, only the chosen one
          visible: the panel always has the height of the longest note at the current width. */}
      <div
        id={PANEL_ID}
        ref={panelRef}
        aria-live="polite"
        data-testid="landing-step-panel"
        className="mt-5 scroll-mt-4 rounded-sm border border-rule bg-card px-5 py-4 lg:mt-6"
      >
        <div className="grid">
          {STEPS.map((step) => {
            const shown = step.step === activeStep.step;
            return (
              <div
                key={step.step}
                aria-hidden={!shown}
                data-testid={shown ? "landing-step-note" : undefined}
                className={cn("col-start-1 row-start-1", !shown && "invisible")}
              >
                <p className="font-serif text-base text-foreground">
                  <span className="text-rubric">Bước {step.step}.</span> {step.title}
                </p>
                <p className="mt-1.5 text-sm leading-relaxed text-foreground">{step.note}</p>
                {!trialSteps.reviewed ? <p className="mt-2 text-xs text-muted-foreground">Bản nháp, đang chờ nhóm luật duyệt.</p> : null}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
