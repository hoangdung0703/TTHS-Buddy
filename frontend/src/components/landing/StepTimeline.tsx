"use client";

import { useState } from "react";

import trialSteps from "@/lib/trialSteps.generated.json";
import { cn } from "@/lib/utils";

// The 11 hearing steps: titles from the state machine, notes from trial_procedure_notes.py, both
// exported to trialSteps.generated.json (backend/app/services/trial_steps_export.py; a backend test
// keeps the copy current). Hover, focus or tap a step to read its note. Desktop: one row with the
// note in a panel below; phone: a vertical list with the note under the chosen step.
export function StepTimeline() {
  const [active, setActive] = useState<number | null>(null);
  const activeStep = trialSteps.steps.find((step) => step.step === active) ?? null;
  const draft = !trialSteps.reviewed;

  return (
    <div data-testid="landing-timeline" onMouseLeave={() => setActive(null)}>
      <ol className="flex flex-col lg:grid lg:grid-cols-11 lg:gap-0">
        {trialSteps.steps.map((step) => {
          const selected = step.step === active;
          return (
            <li key={step.step} className="relative lg:flex lg:flex-col lg:items-center">
              {/* Connecting rule: vertical on the phone list, horizontal on desktop. */}
              <span aria-hidden="true" className={cn("absolute bg-rule", "left-[15px] top-0 h-full w-px lg:left-0 lg:top-[15px] lg:h-px lg:w-full", step.step === 1 && "top-4 lg:left-1/2 lg:top-[15px] lg:w-1/2", step.step === 11 && "h-4 lg:h-px lg:w-1/2")} />
              <button
                type="button"
                data-testid={`landing-step-${step.step}`}
                aria-expanded={selected}
                aria-controls={`landing-step-note-${step.step}`}
                onMouseEnter={() => setActive(step.step)}
                onFocus={() => setActive(step.step)}
                onClick={() => setActive(step.step)}
                className="group relative flex w-full items-start gap-3 py-2 text-left focus-visible:outline-none lg:flex-col lg:items-center lg:gap-2 lg:px-1 lg:py-0 lg:text-center"
              >
                <span
                  className={cn(
                    "relative z-[1] flex h-8 w-8 shrink-0 items-center justify-center rounded-full border font-serif text-sm transition-colors group-focus-visible:ring-2 group-focus-visible:ring-ring",
                    selected ? "border-primary bg-primary text-primary-foreground" : "border-rule bg-background text-rubric group-hover:border-primary"
                  )}
                >
                  {step.step}
                </span>
                <span className={cn("pt-1.5 text-sm leading-snug lg:pt-0 lg:text-xs", selected ? "font-medium text-foreground" : "text-foreground")}>{step.title}</span>
              </button>
              {/* Phone: the note opens in place under the step. */}
              <div
                id={`landing-step-note-${step.step}`}
                hidden={!selected}
                className="mb-2 ml-11 rounded-sm border border-rule bg-card px-3 py-2 text-sm leading-relaxed text-foreground lg:hidden"
              >
                {step.note}
              </div>
            </li>
          );
        })}
      </ol>
      {/* Desktop: one note panel under the row. */}
      <div aria-live="polite" data-testid="landing-step-panel" className="mt-6 hidden min-h-[7.5rem] rounded-sm border border-rule bg-card px-5 py-4 lg:block">
        {activeStep !== null ? (
          <>
            <p className="font-serif text-base text-foreground">
              <span className="text-rubric">Bước {activeStep.step}.</span> {activeStep.title}
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-foreground">{activeStep.note}</p>
          </>
        ) : (
          <p className="text-sm text-muted-foreground">Rê chuột hoặc chạm vào một bước để xem chú giải thủ tục.</p>
        )}
      </div>
      <p className="mt-3 text-xs text-muted-foreground lg:mt-2">
        Chú giải tóm tắt từ BLTTHS 2015 trong dữ liệu của ứng dụng{draft ? ", bản nháp đang chờ nhóm luật duyệt" : ""}; không phải tư vấn pháp lý.
      </p>
      <p className="mt-2 text-xs text-muted-foreground lg:hidden">Chạm vào một bước để xem chú giải.</p>
    </div>
  );
}
