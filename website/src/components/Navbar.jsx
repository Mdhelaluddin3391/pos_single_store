import React, { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { Menu, X } from 'lucide-react';

export default function Navbar({ brandName = 'FinovaPOS' }) {
  const { pathname } = useLocation();
  const isHome = pathname === '/';
  const [open, setOpen] = useState(false);

  const linkCls = (active) =>
    `text-sm transition-colors duration-150 ${
      active ? 'text-[#1F1B16] font-medium' : 'text-[#5E554A] hover:text-[#1F1B16]'
    }`;

  return (
    <header className="sticky top-0 z-40 border-b border-[#1F1B16]/[0.08] bg-[#F7F4EE]/92 backdrop-blur-md">
      <div className="mx-auto flex h-16 max-w-[1200px] items-center justify-between px-6">
        <Link to="/" className="flex items-center gap-2.5 text-[#1F1B16]">
          <img src="/logo.png" alt={brandName} className="h-7 w-7 rounded-md object-contain" />
          <span className="text-[16px] font-medium tracking-[-0.01em]">{brandName}</span>
        </Link>

        <nav className="hidden items-center gap-8 md:flex">
          {isHome ? (
            <>
              <a href="#modules" className={linkCls(false)}>Capabilities</a>
              <a href="#pricing" className={linkCls(false)}>Pricing</a>
              <a href="#download" className={linkCls(false)}>Download</a>
              <a href="#faq" className={linkCls(false)}>Questions</a>
            </>
          ) : (
            <Link to="/" className={linkCls(false)}>Overview</Link>
          )}
          <Link to="/setup-guide" className={linkCls(pathname === '/setup-guide')}>
            Setup guide
          </Link>
        </nav>

        <div className="hidden items-center gap-5 md:flex">
          <Link to="/billing" className={linkCls(pathname === '/billing')}>
            Billing sign in
          </Link>
          <Link
            to="/signup"
            className="btn-tactile inline-flex h-9 items-center rounded-lg bg-[#1F1B16] px-4 text-[13px] font-medium text-[#FDFBF7] hover:bg-[#332D25]"
          >
            Start 30-day trial
          </Link>
        </div>

        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-label="Toggle menu"
          className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-[#1F1B16]/12 text-[#1F1B16] md:hidden"
        >
          {open ? <X className="h-4 w-4" strokeWidth={1.5} /> : <Menu className="h-4 w-4" strokeWidth={1.5} />}
        </button>
      </div>

      {/* Mobile drawer */}
      <div className="accordion-grid md:hidden" data-open={open ? 'true' : 'false'}>
        <div className="border-t border-[#1F1B16]/[0.08] bg-[#FDFBF7] px-6 py-4">
          <div className="flex flex-col gap-3">
            {isHome ? (
              <>
                <a href="#modules" onClick={() => setOpen(false)} className={linkCls(false)}>Capabilities</a>
                <a href="#pricing" onClick={() => setOpen(false)} className={linkCls(false)}>Pricing</a>
                <a href="#download" onClick={() => setOpen(false)} className={linkCls(false)}>Download</a>
              </>
            ) : (
              <Link to="/" onClick={() => setOpen(false)} className={linkCls(false)}>Overview</Link>
            )}
            <Link to="/setup-guide" onClick={() => setOpen(false)} className={linkCls(pathname === '/setup-guide')}>
              Setup guide
            </Link>
            <Link to="/billing" onClick={() => setOpen(false)} className={linkCls(pathname === '/billing')}>
              Billing sign in
            </Link>
            <Link
              to="/signup"
              onClick={() => setOpen(false)}
              className="btn-tactile mt-1 inline-flex h-10 items-center justify-center rounded-lg bg-[#1F1B16] px-4 text-sm font-medium text-[#FDFBF7]"
            >
              Start 30-day trial
            </Link>
          </div>
        </div>
      </div>
    </header>
  );
}
