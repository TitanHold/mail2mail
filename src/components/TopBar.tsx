import { useEffect, useRef, useState } from 'react';
import { Menu, Upload, X } from 'lucide-react';

interface TopBarProps {
  onUploadClick: () => void;
}

const NAV_LINKS = [
  { href: '#sync-progress', label: 'Sync Progress' },
  { href: '#api-latency', label: 'API Latency' },
  { href: '#error-rates', label: 'Error Rates' },
  { href: '#batch-queue', label: 'Batch Queue' },
  { href: '#event-log', label: 'Event Log' },
];

export function TopBar({ onUploadClick }: TopBarProps) {
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const headerRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!mobileMenuOpen) return;

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMobileMenuOpen(false);
      }
    };

    const handlePointerDown = (event: MouseEvent) => {
      if (headerRef.current && !headerRef.current.contains(event.target as Node)) {
        setMobileMenuOpen(false);
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    document.addEventListener('mousedown', handlePointerDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      document.removeEventListener('mousedown', handlePointerDown);
    };
  }, [mobileMenuOpen]);

  return (
    <header
      ref={headerRef}
      className="sticky top-0 z-30 border-b border-slate-200 bg-white/95 backdrop-blur-xs"
    >
      <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-3 sm:gap-8 px-4 sm:px-6 lg:px-8">
        <div className="flex items-center gap-2 whitespace-nowrap shrink-0">
          <a
            href="#overview"
            onClick={() => setMobileMenuOpen(false)}
            className="text-base font-bold tracking-tight text-slate-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 rounded-xs"
          >
            mail2mail
          </a>
          <span className="text-slate-300 select-none" aria-hidden="true">
            /
          </span>
          <span className="text-sm font-medium text-slate-600">
            <span className="hidden sm:inline">JMAP </span>Telemetry
          </span>
        </div>

        <nav aria-label="Dashboard sections" className="hidden md:flex items-center gap-6">
          {NAV_LINKS.map((link) => (
            <a
              key={link.href}
              href={link.href}
              className="text-sm font-medium text-slate-600 hover:text-slate-900 transition-colors whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 rounded-xs"
            >
              {link.label}
            </a>
          ))}
        </nav>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => setMobileMenuOpen((prev) => !prev)}
            aria-expanded={mobileMenuOpen}
            aria-controls="mobile-section-nav"
            aria-label={mobileMenuOpen ? 'Close navigation menu' : 'Open navigation menu'}
            className="inline-flex md:hidden h-10 w-10 items-center justify-center rounded-md border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
          >
            {mobileMenuOpen ? (
              <X className="h-4 w-4" aria-hidden="true" />
            ) : (
              <Menu className="h-4 w-4" aria-hidden="true" />
            )}
          </button>

          <button
            type="button"
            onClick={onUploadClick}
            className="inline-flex h-10 items-center gap-2 rounded-md bg-slate-900 px-3 sm:px-3.5 text-sm font-medium text-white hover:bg-slate-800 active:bg-slate-950 transition-colors whitespace-nowrap shrink-0 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 focus-visible:ring-offset-2"
          >
            <Upload className="h-4 w-4" aria-hidden="true" />
            <span>
              Load Log<span className="hidden sm:inline"> File</span>
            </span>
          </button>
        </div>
      </div>

      {mobileMenuOpen && (
        <nav
          id="mobile-section-nav"
          aria-label="Mobile dashboard sections"
          className="md:hidden border-t border-slate-200 bg-white px-4 py-2 shadow-sm"
        >
          <ul className="flex flex-col divide-y divide-slate-100">
            {NAV_LINKS.map((link) => (
              <li key={link.href}>
                <a
                  href={link.href}
                  onClick={() => setMobileMenuOpen(false)}
                  className="flex min-h-[44px] items-center justify-between text-sm font-medium text-slate-700 hover:text-slate-900 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 rounded-xs"
                >
                  <span>{link.label}</span>
                  <span className="text-xs font-mono text-slate-400" aria-hidden="true">
                    {link.href}
                  </span>
                </a>
              </li>
            ))}
          </ul>
        </nav>
      )}
    </header>
  );
}
