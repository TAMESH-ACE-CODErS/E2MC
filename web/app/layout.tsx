import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "E2MC — Creative Studio",
  description: "Erster Mond Management Console",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
