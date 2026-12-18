import type { Metadata, Viewport } from 'next'
import { Source_Sans_3 } from 'next/font/google'
import './globals.css'

const sourceSans = Source_Sans_3({
  subsets: ['latin'],
  weight: ['300', '400', '600', '700'],
  variable: '--font-sincere',
  display: 'swap',
})

export const metadata: Metadata = {
  title: 'Sahayak | Smart Assistant for Examination Management',
  description:
    'Thoughtful, secure examination paper preparation, syllabus organization, and approval workflows.',
}

export const viewport: Viewport = {
  colorScheme: 'light',
  themeColor: '#293746',
}

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode
}>) {
  return (
    <html lang="en" className={`bg-background ${sourceSans.variable}`}>
      <body className="antialiased font-sans">{children}</body>
    </html>
  )
}
