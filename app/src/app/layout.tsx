import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";

// The fonts live in ./fonts (latin subset, from Google Fonts) instead of
// next/font/google, so a build never depends on reaching Google. On 17 Dec 2026
// Google started serving IBM Plex Sans from URLs with no file extension, which
// crashes next/font/google in Next 15.5 and broke every build. Archivo and Plex
// Sans are variable fonts: one file carries every weight.
const archivo = localFont({
  src: [{ path: "./fonts/archivo-var.woff2", weight: "600 800", style: "normal" }],
  variable: "--font-archivo",
  display: "swap",
});

const plexSans = localFont({
  src: [{ path: "./fonts/plex-sans-var.woff2", weight: "400 600", style: "normal" }],
  variable: "--font-plex-sans",
  display: "swap",
});

const plexMono = localFont({
  src: [
    { path: "./fonts/plex-mono-400.woff2", weight: "400", style: "normal" },
    { path: "./fonts/plex-mono-500.woff2", weight: "500", style: "normal" },
    { path: "./fonts/plex-mono-600.woff2", weight: "600", style: "normal" },
  ],
  variable: "--font-plex-mono",
  display: "swap",
  adjustFontFallback: false,
});

export const metadata: Metadata = {
  title: "Nifty 200 Desk",
  description: "Sector-segmented fundamentals for the Nifty 200, with results tracking.",
};

/**
 * Applies the stored theme before first paint so the page never flashes the
 * wrong ground. Dark is the default: anything that is not an explicit "light" or
 * "system" resolves to it, and if this script never runs at all the stylesheet's
 * unstamped `:root` is dark too, so the failure mode is dark rather than light.
 */
const themeBootstrap = `
try {
  var t = localStorage.getItem("n200-theme");
  document.documentElement.setAttribute("data-theme", t === "light" || t === "system" ? t : "dark");
} catch (e) {}
`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeBootstrap }} />
      </head>
      <body className={`${archivo.variable} ${plexSans.variable} ${plexMono.variable}`}>
        {children}
      </body>
    </html>
  );
}
