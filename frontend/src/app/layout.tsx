import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";

import "./globals.css";
import { ServiceWorkerRegistration } from "@/components/pwa/ServiceWorkerRegistration";

// Self-hosted Inter and Fraunces (SIL OFL 1.1, licences in ./fonts). next/font/google declares every
// subset of a family, and Google's latin-ext range overlaps the vietnamese one (Đ, ơ, ư, ă, ỳ, ₫...),
// so browsers fetched the latin-ext files too, unpreloaded. Each file here is one variable (wght)
// font covering exactly Google's latin + vietnamese unicode-ranges. The weight ranges match the
// weights loaded before, so lighter or bolder requests clamp to the same faces as before.
// Fallback faces ("Inter Fallback", "Fraunces Fallback") live in globals.css with the metrics
// next/font/google used: next/font/local would measure Fraunces at its default master (wght 900)
// and size the swap-period fallback too large.
const inter = localFont({
  src: "./fonts/inter-latin-vi.woff2",
  weight: "400 700",
  style: "normal",
  declarations: [{ prop: "font-family", value: "Inter" }],
  adjustFontFallback: false,
  fallback: ["Inter Fallback"],
  variable: "--font-sans",
  display: "swap"
});

// Upright Fraunces is the landing hero (LCP), so it is preloaded.
const fraunces = localFont({
  src: "./fonts/fraunces-latin-vi.woff2",
  weight: "400 600",
  style: "normal",
  declarations: [{ prop: "font-family", value: "Fraunces" }],
  adjustFontFallback: false,
  fallback: ["Fraunces Fallback"],
  variable: "--font-serif",
  display: "swap"
});

// Italic Fraunces joins the same family but is not preloaded: only a few words use it (/register).
const frauncesItalic = localFont({
  src: "./fonts/fraunces-italic-latin-vi.woff2",
  weight: "400 600",
  style: "italic",
  declarations: [{ prop: "font-family", value: "Fraunces" }],
  adjustFontFallback: false,
  preload: false,
  variable: "--font-serif-italic",
  display: "swap"
});

export const metadata: Metadata = {
  title: "TTHS Buddy",
  description: "AI study assistant scaffold for criminal procedure law",
  manifest: "/manifest.webmanifest",
  icons: {
    icon: [
      { url: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
      { url: "/icons/icon-512.png", sizes: "512x512", type: "image/png" }
    ],
    apple: [{ url: "/icons/apple-touch-icon.png", sizes: "180x180", type: "image/png" }]
  }
};

export const viewport: Viewport = {
  themeColor: "#1E2460"
};

export default function RootLayout({
  children
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="vi" className={`${inter.variable} ${fraunces.variable} ${frauncesItalic.variable}`}>
      <body>
        {children}
        <ServiceWorkerRegistration />
      </body>
    </html>
  );
}
