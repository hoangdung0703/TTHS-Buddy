import type { Metadata } from "next";
import Link from "next/link";
import {
  ArrowRight,
  BookOpenText,
  Briefcase,
  Eye,
  Gavel,
  ListChecks,
  type LucideIcon,
  NotebookPen,
  Scale,
  ScrollText,
  UserRound
} from "lucide-react";

import { ArticleLookup } from "@/components/landing/ArticleLookup";
import { LandingArticleChip } from "@/components/landing/LandingArticleChip";
import { StepTimeline } from "@/components/landing/StepTimeline";
import { BackendWarmUp } from "@/components/system/BackendWarmUp";
import { signInPath } from "@/lib/authRedirect";
import { ROLE_CARDS } from "@/lib/trialRoles";
import { cn } from "@/lib/utils";

const TITLE = "TTHS Buddy · Học Tố tụng hình sự";
const DESCRIPTION =
  "Trợ lý AI trả lời có dẫn điều luật, vở ghi thông minh và phiên tòa giả định nhiều vai, dựa trên BLTTHS 2015 sửa đổi. Miễn phí cho sinh viên.";

export const metadata: Metadata = {
  title: TITLE,
  description: DESCRIPTION,
  openGraph: { title: TITLE, description: DESCRIPTION, siteName: "TTHS Buddy", locale: "vi_VN", type: "website" },
  twitter: { card: "summary", title: TITLE, description: DESCRIPTION }
};

const START_HREF = "/register";
const CONTAINER = "mx-auto w-full max-w-6xl px-4 sm:px-6 lg:px-8";

// Links do not prefetch on scroll into view: every target is behind sign-in, and prefetching them
// would download the Supabase client for visitors who only read this page (hover still prefetches).
// Printed-statute look: paper background, ink text, serif headings, navy as the one accent,
// rubric red only for Điều numbers, hairline rules, small radii.
const primaryButton =
  "inline-flex h-11 items-center justify-center gap-2 rounded-sm bg-primary px-5 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background";
const secondaryButton =
  "inline-flex h-11 items-center justify-center gap-2 rounded-sm border border-primary/30 px-5 text-sm font-medium text-primary transition-colors hover:border-primary hover:bg-card focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background";

const ROLE_ICONS: Record<string, LucideIcon> = {
  ksv: ScrollText,
  luat_su: Briefcase,
  bi_cao: UserRound,
  chu_toa: Gavel,
  thu_ky: NotebookPen,
  nguoi_xem: Eye
};

// Static preview, written for this page (not a real session): fictional people and places under the
// app's conventions (abstract place names, names shortened), no Điều cited.
const PREVIEW_LINES: { speaker: string; step: number; text: string; side: "left" | "right" }[] = [
  {
    speaker: "Chủ tọa",
    step: 4,
    side: "left",
    text: "Bị cáo Phạm Văn T, bị cáo đã nghe bản cáo trạng. Bị cáo có ý kiến gì về nội dung cáo trạng không?"
  },
  {
    speaker: "Bị cáo",
    step: 4,
    side: "right",
    text: "Thưa Hội đồng xét xử, bị cáo đã nghe rõ. Bị cáo xin trình bày lại sự việc tối hôm đó ở phường A, tỉnh X."
  },
  {
    speaker: "Kiểm sát viên",
    step: 5,
    side: "left",
    text: "Bị cáo cho biết, khi vào nhà bị hại Nguyễn Thị H, bị cáo đã lấy những tài sản gì và để ở đâu?"
  },
  { speaker: "Bị cáo", step: 5, side: "right", text: "Bị cáo xin không trả lời câu hỏi này." }
];

// How the chat's citation check (Rule 9, backend rag_service) actually works; see the paragraph
// under the heading for which answers it blocks before sending.
const CHECK_STEPS: { title: string; text: string }[] = [
  { title: "Câu hỏi", text: "Bạn hỏi bằng lời thường hoặc nêu thẳng số Điều." },
  { title: "Tra văn bản luật", text: "Tìm các Điều liên quan trong BLTTHS, BLHS và văn bản khác đã nạp." },
  { title: "Kiểm tra trích dẫn", text: "Code đối chiếu từng số Điều trong câu trả lời với văn bản vừa tra được." },
  { title: "Câu trả lời", text: "Kèm chip điều luật; bấm vào để đọc toàn văn Điều." }
];

function SectionHeading({ id, eyebrow, title, children }: { id?: string; eyebrow: string; title: string; children?: React.ReactNode }) {
  return (
    <div className="mb-8 max-w-3xl">
      <p className="mb-2 text-xs font-medium uppercase tracking-[0.14em] text-muted-foreground">{eyebrow}</p>
      <h2 id={id} className="scroll-mt-6 font-serif text-[1.75rem] font-normal leading-tight tracking-tight text-foreground sm:text-[2rem]">
        {title}
      </h2>
      {children ? <div className="mt-3 text-base leading-relaxed text-foreground/85">{children}</div> : null}
    </div>
  );
}

export default function HomePage() {
  return (
    <div className="min-h-screen overflow-x-hidden bg-background font-sans text-foreground">
      <BackendWarmUp />

      {/* a. Top bar */}
      <header className="border-b border-rule">
        <div className={cn(CONTAINER, "flex items-center justify-between gap-3 py-4")}>
          <Link prefetch={false} href="/" className="flex min-w-0 items-center gap-2.5">
            <span className="hidden h-9 w-9 shrink-0 items-center justify-center rounded-sm bg-primary text-primary-foreground sm:flex">
              <Scale className="h-4 w-4" aria-hidden="true" />
            </span>
            <span className="flex min-w-0 flex-col leading-tight">
              <span className="whitespace-nowrap font-serif text-lg text-foreground">TTHS Buddy</span>
              <span className="whitespace-nowrap text-xs text-muted-foreground">Học tập · BLTTHS 2015</span>
            </span>
          </Link>
          <nav className="flex shrink-0 items-center gap-1 sm:gap-4" aria-label="Tài khoản">
            <Link prefetch={false} href="/login" className="inline-flex h-11 items-center px-2 text-sm text-foreground hover:text-primary hover:underline hover:underline-offset-4">
              Đăng nhập
            </Link>
            <Link prefetch={false} href={START_HREF} className={cn(primaryButton, "px-3 sm:px-4")}>
              Vào học thử
            </Link>
          </nav>
        </div>
      </header>

      <main>
        {/* b. Hero */}
        <section className={cn(CONTAINER, "grid gap-10 py-12 sm:py-16 lg:grid-cols-[1.05fr_0.95fr] lg:items-center lg:gap-14 lg:py-20")}>
          <div>
            <h1 className="font-serif text-[2.1rem] font-normal leading-[1.15] tracking-tight text-foreground sm:text-[2.6rem] lg:text-[3rem]">
              Học Tố tụng hình sự bằng cách hỏi, ghi chép và đứng vào phiên tòa
            </h1>
            <p className="mt-5 max-w-xl text-lg leading-relaxed text-foreground/85">
              Trợ lý AI trả lời có dẫn điều luật, vở ghi thông minh và phiên tòa giả định nhiều vai, dựa trên BLTTHS 2015 sửa đổi.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <Link prefetch={false} href={START_HREF} className={primaryButton}>
                Vào học thử
                <ArrowRight className="h-4 w-4" aria-hidden="true" />
              </Link>
              <a href="#phien-toa" className={secondaryButton}>
                Xem phiên tòa giả định
              </a>
            </div>
          </div>

          {/* Static chat card: no API call; every claim is checked against the corpus text of the cited Điều. */}
          <figure className="rounded-md border border-rule bg-card shadow-[0_1px_0_hsl(var(--rule))]" data-testid="landing-chat-card" aria-label="Ví dụ một câu hỏi và câu trả lời">
            <div className="flex items-center justify-between border-b border-rule px-5 py-3">
              <span className="text-xs font-medium uppercase tracking-[0.12em] text-muted-foreground">Trợ lý AI · ví dụ</span>
              <span className="text-xs text-muted-foreground">BLTTHS 2015</span>
            </div>
            <div className="flex flex-col gap-4 px-5 py-5">
              <p className="ml-auto max-w-[85%] rounded-md bg-primary px-4 py-2.5 text-sm leading-relaxed text-primary-foreground">
                Bị cáo có quyền từ chối trả lời câu hỏi không?
              </p>
              <div className="text-[0.95rem] leading-relaxed text-foreground">
                <p>
                  Bị cáo có quyền trình bày lời khai, trình bày ý kiến, không buộc phải đưa ra lời khai chống lại chính mình hoặc buộc phải nhận mình có tội.
                </p>
                <p className="mt-3">
                  Nếu bị cáo không trả lời các câu hỏi, Hội đồng xét xử, Kiểm sát viên, người bào chữa tiếp tục hỏi những người khác và xem xét vật chứng, tài liệu có liên quan đến vụ án.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2 border-t border-dashed border-rule pt-4">
                <span className="text-xs text-muted-foreground">Căn cứ:</span>
                <LandingArticleChip dieu="61" code="bltths" detail="điểm h khoản 2" />
                <LandingArticleChip dieu="309" code="bltths" detail="khoản 3" />
              </div>
            </div>
          </figure>
        </section>

        {/* c. Quick article lookup */}
        <section className="border-y border-rule bg-card/60" aria-labelledby="tra-nhanh">
          <div className={cn(CONTAINER, "grid gap-6 py-10 md:grid-cols-[1fr_1.2fr] md:items-center md:gap-12")}>
            <div>
              <h2 id="tra-nhanh" className="font-serif text-2xl text-foreground">
                Tra nhanh một điều luật
              </h2>
              <p className="mt-2 text-base leading-relaxed text-foreground/85">Gõ số Điều kèm tên bộ luật để đọc toàn văn, đúng như trong dữ liệu của trợ lý.</p>
            </div>
            <ArticleLookup />
          </div>
        </section>

        {/* d. Citation check (Rule 9) */}
        <section className={cn(CONTAINER, "py-16 sm:py-20")} aria-labelledby="dan-dieu-luat">
          <SectionHeading id="dan-dieu-luat" eyebrow="Trợ lý AI" title="Trả lời có dẫn điều luật, và trích dẫn được kiểm bằng code">
            <p>
              Trợ lý chỉ được dẫn những Điều có trong văn bản luật vừa tra được cho câu hỏi của bạn. Với câu trả lời có dùng thêm tài liệu tham khảo, hoặc gồm nhiều phần, việc đối chiếu chạy trước khi gửi: chỉ cần một số Điều không có trong văn bản đã tra, cả câu trả lời bị loại và thay bằng một thông báo, không sửa từng chỗ. Câu trả lời thông thường hiện dần khi đang tạo và được đối chiếu lại sau đó để theo dõi.
            </p>
          </SectionHeading>

          <ol className="grid gap-3 md:grid-cols-4 md:gap-0" data-testid="landing-check-flow">
            {CHECK_STEPS.map((step, index) => (
              <li key={step.title} className="relative flex gap-3 md:flex-col md:gap-0 md:pr-6">
                <div className="flex flex-col items-center md:flex-row">
                  <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-primary/40 bg-background font-serif text-sm text-primary">
                    {index + 1}
                  </span>
                  {index < CHECK_STEPS.length - 1 ? <span aria-hidden="true" className="mt-1 w-px flex-1 bg-rule md:ml-2 md:mt-0 md:h-px md:w-auto" /> : null}
                </div>
                <div className="pb-3 md:pb-0 md:pt-3">
                  <h3 className="font-serif text-lg text-foreground">{step.title}</h3>
                  <p className="mt-1 text-sm leading-relaxed text-foreground/85">{step.text}</p>
                  {index === 2 ? (
                    <p className="mt-3 inline-flex items-start gap-2 rounded-sm border border-rubric/40 bg-background px-3 py-2 text-sm text-rubric" data-testid="landing-check-reject">
                      <span aria-hidden="true">↳</span>
                      <span>
                        <strong className="font-semibold">Dẫn sai → loại.</strong> Với câu trả lời được kiểm trước khi gửi, chỉ cần dẫn một Điều không có trong văn bản đã tra là cả câu trả lời bị thay bằng thông báo.
                      </span>
                    </p>
                  ) : null}
                </div>
              </li>
            ))}
          </ol>
        </section>

        {/* e. Mock trial */}
        <section className="border-t border-rule bg-card/60" aria-labelledby="phien-toa">
          <div className={cn(CONTAINER, "py-16 sm:py-20")}>
            <SectionHeading id="phien-toa" eyebrow="Phiên tòa giả định" title="Đứng vào một phiên tòa sơ thẩm, ở vai bạn chọn">
              <p>Hệ thống dựng hồ sơ vụ án giả định và đóng các vai còn lại. Phiên tòa đi đủ 11 bước, từ báo cáo sự có mặt tới tuyên án.</p>
            </SectionHeading>

            <div className="grid gap-10 lg:grid-cols-[1fr_1fr] lg:gap-12">
              <div>
                <h3 className="mb-3 text-sm font-medium text-foreground">Chọn vai</h3>
                <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-1" data-testid="landing-roles">
                  {ROLE_CARDS.map((card) => {
                    const Icon = ROLE_ICONS[card.key] ?? UserRound;
                    return (
                      <li key={card.key}>
                        <Link prefetch={false}
                          href={signInPath(`/trial/new?role=${card.key}`)}
                          data-testid={`landing-role-${card.key}`}
                          className="group flex h-full items-center gap-3 rounded-sm border border-rule bg-background px-3 py-2.5 transition-colors hover:border-primary/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        >
                          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-sm border border-rule text-primary group-hover:border-primary/50">
                            <Icon className="h-4 w-4" aria-hidden="true" />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block font-serif text-base leading-snug text-foreground">{card.label}</span>
                            <span className="block text-[0.8rem] leading-snug text-muted-foreground">{card.description}</span>
                          </span>
                          <ArrowRight className="h-4 w-4 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary" aria-hidden="true" />
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              </div>

              <figure className="flex flex-col rounded-md border border-rule bg-background" data-testid="landing-preview" aria-label="Xem trước diễn biến phiên tòa">
                <div className="flex items-center justify-between gap-3 border-b border-rule px-4 py-3">
                  <span className="text-sm font-medium text-foreground">Diễn biến phiên tòa</span>
                  <span className="text-xs text-muted-foreground">Minh họa · giả định</span>
                </div>
                <ol className="flex flex-1 flex-col gap-3 px-4 py-4">
                  {PREVIEW_LINES.map((line, index) => (
                    <li key={index} className={cn("flex max-w-[88%] flex-col gap-1", line.side === "right" && "ml-auto items-end")}>
                      <span className="text-xs text-muted-foreground">
                        <span className="font-medium text-foreground">{line.speaker}</span> · Bước {line.step}
                      </span>
                      <p
                        className={cn(
                          "rounded-md px-3.5 py-2 text-sm leading-relaxed",
                          line.side === "right" ? "bg-primary text-primary-foreground" : "border border-rule bg-card text-foreground"
                        )}
                      >
                        {line.text}
                      </p>
                    </li>
                  ))}
                </ol>
                <figcaption className="border-t border-rule px-4 py-3 text-xs text-muted-foreground">
                  Nhân vật, địa danh và tình tiết đều là giả định.
                </figcaption>
              </figure>
            </div>

            <div className="mt-14">
              <h3 className="mb-5 font-serif text-xl text-foreground">11 bước của phiên tòa</h3>
              <StepTimeline />
            </div>
          </div>
        </section>

        {/* f. Other features */}
        <section className={cn(CONTAINER, "py-16 sm:py-20")} aria-labelledby="tinh-nang">
          <h2 id="tinh-nang" className="sr-only">
            Tính năng khác
          </h2>
          <div className="grid gap-4 md:grid-cols-2">
            <FeatureCard icon={BookOpenText} title="Vở ghi" text="Ghi chép và hỏi lại ngay trong ghi chú của bạn." href={signInPath("/notes")} testId="landing-feature-notes" />
            <FeatureCard icon={ListChecks} title="Trắc nghiệm" text="Ôn tập theo chương." href={signInPath("/quiz")} testId="landing-feature-quiz" />
          </div>
        </section>

        {/* g. Honesty strip */}
        <section className="border-y border-rule bg-card" aria-label="Về dữ liệu và phạm vi">
          <p className={cn(CONTAINER, "py-6 text-sm leading-relaxed text-foreground")} data-testid="landing-honesty">
            Dữ liệu: BLTTHS 2015 (sửa đổi, bổ sung) và BLHS. Đây là công cụ học tập, không phải tư vấn pháp lý. Phiên tòa giả định là mô phỏng, nhân vật và tình tiết đều là giả định.
          </p>
        </section>

        {/* h. Final call to action */}
        <section className={cn(CONTAINER, "flex flex-col items-start gap-5 py-16 sm:flex-row sm:items-center sm:justify-between sm:py-20")}>
          <div>
            <h2 className="font-serif text-[1.75rem] leading-tight text-foreground sm:text-[2rem]">Bắt đầu học miễn phí</h2>
            <p className="mt-2 text-base text-foreground/85">Luôn miễn phí cho sinh viên.</p>
          </div>
          <Link prefetch={false} href={START_HREF} className={primaryButton}>
            Vào học thử
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        </section>
      </main>

      <footer className="border-t border-rule">
        <p className={cn(CONTAINER, "py-6 font-serif text-sm text-muted-foreground")}>TTHS Buddy · Dự án học tập</p>
      </footer>
    </div>
  );
}

function FeatureCard({ icon: Icon, title, text, href, testId }: { icon: LucideIcon; title: string; text: string; href: string; testId: string }) {
  return (
    <Link prefetch={false}
      href={href}
      data-testid={testId}
      className="group flex items-start gap-4 rounded-sm border border-rule bg-card px-5 py-4 transition-colors hover:border-primary/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-sm border border-rule text-primary">
        <Icon className="h-5 w-5" aria-hidden="true" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block font-serif text-lg text-foreground">{title}</span>
        <span className="block text-sm leading-relaxed text-foreground/85">{text}</span>
      </span>
      <ArrowRight className="mt-1 h-4 w-4 shrink-0 text-muted-foreground group-hover:text-primary" aria-hidden="true" />
    </Link>
  );
}
