import './globals.css';
import type { Metadata } from 'next';
import IdentityHeader from '@/components/identity-header';

export const metadata: Metadata = {
  title: 'AtlasOps | AI Automation Control Centre',
  description: 'Operational AI automation for regulated and high-impact business workflows.',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <IdentityHeader />
        {children}
      </body>
    </html>
  );
}
