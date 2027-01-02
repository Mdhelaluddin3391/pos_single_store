import React from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ArrowRight } from 'lucide-react';

export default function Navbar({ brandName = 'FinovaPOS' }) {
  const { pathname } = useLocation();
  const isHome = pathname === '/';

  return (
    <header className="sticky top-0 z-40 border-b border-slate-800/80 bg-[#0B1120]/90 backdrop-blur-md">
      <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-5">
        <Link to="/" className="flex items-center gap-2.5 text-white hover:opacity-95">
          <img src="/logo.png" alt={brandName} className="h-8 w-8 rounded-lg object-contain" />
          <div className="leading-tight">
            <span className="text-[15px] font-bold tracking-tight text-slate-50">{brandName}</span>
            <span className="ml-2 hidden rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-400 sm:inline-block">
              Single-Store POS
            </span>
          </div>
        </Link>

        <nav className="hidden items-center gap-7 text-sm font-medium text-slate-300 md:flex">
          {isHome ? (
            <>
              <a href="#modules" className="hover:text-white">Features</a>
              <a href="#pricing" className="hover:text-white">Pricing</a>
              <a href="#download" className="hover:text-white">Download</a>
              <a href="#faq" className="hover:text-white">FAQ</a>
            </>
          ) : (
            <Link to="/" className="hover:text-white">Home</Link>
          )}
          <Link to="/setup-guide" className={pathname === '/setup-guide' ? 'text-white' : 'hover:text-white'}>
            Setup Guide
          </Link>
          <Link to="/billing" className={pathname === '/billing' ? 'text-emerald-400' : 'hover:text-white'}>
            Billing &amp; Renew
          </Link>
        </nav>

        <div className="flex items-center gap-2.5">
          <Link
            to="/billing"
            className="rounded-lg border border-slate-700 px-3.5 py-2 text-xs font-semibold text-slate-200 hover:border-slate-500 hover:text-white"
          >
            Sign In
          </Link>
          <Link
            to="/signup"
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-500"
          >
            Start Free Trial
            <ArrowRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </div>
    </header>
  );
}
