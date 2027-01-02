import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowRight,
  Check,
  ChevronDown,
  Download,
  Globe,
  HardDrive,
  Laptop,
  Monitor,
  ShieldCheck,
  Smartphone,
  CreditCard,
} from 'lucide-react';
import Navbar from '../components/Navbar';
import { apiRequest, fmtMoney } from '../lib/api';

const DEFAULT_WIN = 'https://github.com/Mdhelaluddin3391/pos_single_store/releases/latest/download/FinovaPOS-Windows.exe';
const DEFAULT_LIN = 'https://github.com/Mdhelaluddin3391/pos_single_store/releases/latest/download/FinovaPOS-Linux';

export default function LandingPage() {
  const [data, setData] = useState(null);
  const [currency, setCurrency] = useState('INR');
  const [cycle, setCycle] = useState('MONTHLY');
  const [openFaq, setOpenFaq] = useState(0);

  useEffect(() => {
    apiRequest('/saas/site/')
      .then((d) => setData(d))
      .catch(() => {});
  }, []);

  const site = data?.site || {};
  const plans = data?.plans || [];
  const mainPlan = plans[0] || {
    code: 'OFFLINE_POS',
    name: 'Retail POS',
    tagline: 'Single retail store — up to 5 billing counters',
    price_monthly: 499,
    price_yearly: 4999,
    price_monthly_usd: 7,
    price_yearly_usd: 69,
    trial_days: 30,
    max_counters: 5,
    features_list: [
      '1 Single-Store Retail POS Workspace',
      'Up to 5 simultaneous billing counters (Windows & Linux PCs)',
      'Offline SQLite queue — keeps billing even without internet',
      'FinovaPOS Store Companion App (Android wireless scanner & QR)',
      'Inventory, GRN, Expiry Batches, Suppliers & PO QR Verify',
      'Barcode & Price Sticker Studio (Thermal TSPL/ZPL + A4 sheets)',
      '3-Tier Cashbook, Pay Later Ledger, GSTR-1 & Tally Prime XML',
      'Unlimited staff accounts with Manager PIN & role security',
    ],
  };

  const price =
    currency === 'USD'
      ? cycle === 'YEARLY'
        ? mainPlan.price_yearly_usd || 69
        : mainPlan.price_monthly_usd || 7
      : cycle === 'YEARLY'
        ? mainPlan.price_yearly || 4999
        : mainPlan.price_monthly || 499;

  const winUrl = site?.downloads?.windows_exe || DEFAULT_WIN;
  const linUrl = site?.downloads?.linux_appimage || DEFAULT_LIN;
  const androidUrl = site?.downloads?.android_store || '';
  const modules = site?.modules?.length ? site.modules : [];
  const faqs = site?.faqs?.length ? site.faqs : [];

  return (
    <div className="min-h-screen bg-[#0B1120] text-[#EEF2F6]">
      {site?.announcement_enabled !== false && (
        <div className="border-b border-emerald-500/20 bg-emerald-950/40 px-4 py-2 text-center text-xs font-medium text-emerald-300">
          {site?.announcement_text ||
            'Start with a 30-day free trial — no card required, zero auto-charge. India (UPI/Razorpay) & International (Stripe) supported.'}
        </div>
      )}

      <Navbar brandName={site?.brand_name || 'FinovaPOS'} />

      {/* HERO */}
      <section className="mx-auto max-w-6xl px-5 pb-16 pt-16 sm:pt-20">
        <div className="grid items-center gap-12 lg:grid-cols-12">
          <div className="lg:col-span-7">
            <div className="inline-flex items-center gap-2 rounded-full border border-slate-800 bg-slate-900/70 px-3 py-1 text-xs font-medium text-slate-300">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
              Single-Store Retail OS · Windows, Linux &amp; Android
            </div>
            <h1 className="mt-5 text-4xl font-bold leading-[1.12] tracking-tight text-white sm:text-5xl">
              {site?.hero_title || 'Fast offline-first POS built for single retail stores.'}
            </h1>
            <p className="mt-5 max-w-xl text-base leading-relaxed text-slate-400">
              {site?.hero_subtitle ||
                'Run up to 5 billing counters in one store with native Windows & Linux speed, local SQLite offline billing, barcode studio, Pay Later ledgers, and CA-ready GST & Tally exports.'}
            </p>

            <div className="mt-8 flex flex-wrap items-center gap-3">
              <Link
                to="/signup"
                className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 px-5 py-3 text-sm font-semibold text-white hover:bg-emerald-500"
              >
                {site?.hero_cta_primary || 'Start 30-day free trial'}
                <ArrowRight className="h-4 w-4" />
              </Link>
              <a
                href="#download"
                className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-5 py-3 text-sm font-semibold text-slate-200 hover:border-slate-500 hover:text-white"
              >
                <Download className="h-4 w-4" />
                Download Desktop App
              </a>
            </div>

            <div className="mt-8 grid max-w-lg grid-cols-3 divide-x divide-slate-800 border-t border-slate-800 pt-6 text-xs">
              <div className="pr-4">
                <div className="text-lg font-bold tabular-nums text-white">1 Store</div>
                <div className="text-slate-400">Dedicated isolated workspace</div>
              </div>
              <div className="px-4">
                <div className="text-lg font-bold tabular-nums text-white">Up to 5 PCs</div>
                <div className="text-slate-400">6-digit counter activation</div>
              </div>
              <div className="pl-4">
                <div className="text-lg font-bold tabular-nums text-white">30 Days</div>
                <div className="text-slate-400">Free trial · zero card needed</div>
              </div>
            </div>
          </div>

          {/* Right: Crisp Product Spec Card */}
          <div className="lg:col-span-5">
            <div className="rounded-2xl border border-slate-800 bg-[#111827] p-6">
              <div className="flex items-center justify-between border-b border-slate-800 pb-4">
                <div className="flex items-center gap-2.5">
                  <img src="/logo.png" alt="FinovaPOS" className="h-7 w-7 rounded-md" />
                  <div>
                    <div className="text-sm font-semibold text-white">FinovaPOS Counter 1</div>
                    <div className="text-[11px] text-slate-400">Native Qt 6 · Offline SQLite Ready</div>
                  </div>
                </div>
                <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-400">
                  v{site?.desktop_app_version || '1.0.21'}
                </span>
              </div>

              <div className="mt-4 divide-y divide-slate-800/80 text-xs">
                {[
                  ['Store Profiles', 'Grocery · Supermarket · Apparel · Pharmacy · Electronics'],
                  ['Counter Hardware', '58/80mm Thermal · TSPL/ZPL Labels · Cash Drawer · 2nd Screen'],
                  ['Offline Continuity', 'Instant local barcode lookup & queued sync when offline'],
                  ['Accounting & Tax', '3-Tier Cashbook · Pay Later · GSTR-1 · Tally Prime XML'],
                  ['Payments Accepted', 'India Razorpay (UPI/Cards) · Intl Stripe (USD) · Direct UPI'],
                ].map(([k, v]) => (
                  <div key={k} className="flex justify-between gap-4 py-3">
                    <span className="shrink-0 font-medium text-slate-400">{k}</span>
                    <span className="text-right font-medium text-slate-200">{v}</span>
                  </div>
                ))}
              </div>

              <div className="mt-5 flex items-center justify-between rounded-lg border border-slate-800 bg-[#0B1120] px-4 py-3 text-xs">
                <span className="text-slate-400">Already subscribed?</span>
                <Link to="/billing" className="font-semibold text-emerald-400 hover:text-emerald-300">
                  Open Billing &amp; Invoices →
                </Link>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* MODULES */}
      <section id="modules" className="border-t border-slate-800/80 py-16">
        <div className="mx-auto max-w-6xl px-5">
          <div className="max-w-2xl">
            <p className="text-xs font-semibold uppercase tracking-wider text-emerald-400">
              Complete Single-Store Suite
            </p>
            <h2 className="mt-2 text-2xl font-bold tracking-tight text-white sm:text-3xl">
              Everything one retail shop needs — zero multi-branch bloat.
            </h2>
          </div>

          <div className="mt-10 grid gap-px overflow-hidden rounded-xl border border-slate-800 bg-slate-800 sm:grid-cols-2 lg:grid-cols-3">
            {modules.map((m) => (
              <div key={m.key || m.title} className="bg-[#0F172A] p-6">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-semibold uppercase tracking-wide text-emerald-400">
                    {m.category}
                  </span>
                  <span className="text-[11px] text-slate-500">{m.included_in}</span>
                </div>
                <h3 className="mt-2.5 text-base font-semibold text-white">{m.title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-slate-400">{m.summary}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* PRICING (SINGLE-STORE ONLY, INDIA INR + INTERNATIONAL USD) */}
      <section id="pricing" className="border-t border-slate-800/80 py-16">
        <div className="mx-auto max-w-5xl px-5">
          <div className="flex flex-col justify-between gap-6 sm:flex-row sm:items-end">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wider text-emerald-400">
                Simple Single-Store Pricing
              </p>
              <h2 className="mt-2 text-2xl font-bold tracking-tight text-white sm:text-3xl">
                One transparent plan. India &amp; International.
              </h2>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-1 text-xs font-semibold">
                <button
                  type="button"
                  onClick={() => setCurrency('INR')}
                  className={`rounded-md px-3 py-1.5 ${currency === 'INR' ? 'bg-slate-800 text-white' : 'text-slate-400 hover:text-slate-200'}`}
                >
                  India (₹ INR)
                </button>
                <button
                  type="button"
                  onClick={() => setCurrency('USD')}
                  className={`rounded-md px-3 py-1.5 ${currency === 'USD' ? 'bg-slate-800 text-white' : 'text-slate-400 hover:text-slate-200'}`}
                >
                  International ($ USD)
                </button>
              </div>

              <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-1 text-xs font-semibold">
                <button
                  type="button"
                  onClick={() => setCycle('MONTHLY')}
                  className={`rounded-md px-3 py-1.5 ${cycle === 'MONTHLY' ? 'bg-emerald-600 text-white' : 'text-slate-400 hover:text-slate-200'}`}
                >
                  Monthly
                </button>
                <button
                  type="button"
                  onClick={() => setCycle('YEARLY')}
                  className={`rounded-md px-3 py-1.5 ${cycle === 'YEARLY' ? 'bg-emerald-600 text-white' : 'text-slate-400 hover:text-slate-200'}`}
                >
                  Yearly (Save ~17%)
                </button>
              </div>
            </div>
          </div>

          <div className="mt-8 rounded-2xl border border-slate-800 bg-[#111827] p-8">
            <div className="grid gap-8 lg:grid-cols-12">
              <div className="flex flex-col justify-between lg:col-span-5 lg:border-r lg:border-slate-800 lg:pr-8">
                <div>
                  <span className="inline-block rounded border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-semibold text-emerald-400">
                    {mainPlan.badge_text || 'Single Store'}
                  </span>
                  <h3 className="mt-3 text-2xl font-bold text-white">{mainPlan.name}</h3>
                  <p className="mt-1.5 text-sm text-slate-400">{mainPlan.tagline}</p>

                  <div className="mt-6 flex items-baseline gap-2">
                    <span className="text-4xl font-bold tabular-nums text-white">
                      {fmtMoney(price, currency)}
                    </span>
                    <span className="text-sm text-slate-400">
                      / {cycle === 'YEARLY' ? 'year' : 'month'}
                    </span>
                  </div>
                  <p className="mt-2 text-xs font-medium text-emerald-400">
                    Includes {mainPlan.trial_days || 30}-day free trial · Zero card required
                  </p>
                </div>

                <div className="mt-7 space-y-2.5">
                  <Link
                    to={`/signup?currency=${currency}&cycle=${cycle}`}
                    className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-3 text-sm font-semibold text-white hover:bg-emerald-500"
                  >
                    Start Free Trial Now
                    <ArrowRight className="h-4 w-4" />
                  </Link>
                  <Link
                    to="/billing"
                    className="flex w-full items-center justify-center rounded-lg border border-slate-700 px-4 py-2.5 text-xs font-semibold text-slate-300 hover:border-slate-500 hover:text-white"
                  >
                    Existing Customer? Renew or Pay Invoice
                  </Link>
                </div>
              </div>

              <div className="lg:col-span-7">
                <div className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Included in every Single-Store subscription
                </div>
                <ul className="mt-4 grid gap-3 sm:grid-cols-2">
                  {(mainPlan.features_list || []).map((feat, idx) => (
                    <li key={idx} className="flex items-start gap-2.5 text-sm text-slate-300">
                      <Check className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>

                <div className="mt-6 flex flex-wrap items-center gap-4 border-t border-slate-800 pt-5 text-xs text-slate-400">
                  <span className="inline-flex items-center gap-1.5">
                    <CreditCard className="h-3.5 w-3.5 text-emerald-400" />
                    India: Razorpay (UPI, RuPay, Cards, Netbanking) &amp; Direct UPI/Bank
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <Globe className="h-3.5 w-3.5 text-sky-400" />
                    International: Stripe (Visa, Mastercard, Amex, Apple Pay)
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* DOWNLOADS */}
      <section id="download" className="border-t border-slate-800/80 py-16">
        <div className="mx-auto max-w-6xl px-5">
          <p className="text-xs font-semibold uppercase tracking-wider text-emerald-400">
            Native Software Downloads
          </p>
          <h2 className="mt-2 text-2xl font-bold tracking-tight text-white sm:text-3xl">
            Install FinovaPOS v{site?.desktop_app_version || '1.0.21'} on your counter
          </h2>

          <div className="mt-8 grid gap-5 md:grid-cols-3">
            <div className="flex flex-col justify-between rounded-xl border border-slate-800 bg-[#111827] p-6">
              <div>
                <Monitor className="h-6 w-6 text-emerald-400" />
                <h3 className="mt-4 text-base font-semibold text-white">Windows Desktop POS</h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                  Windows 10 / 11 (64-bit). Direct USB/LAN thermal &amp; barcode printer support, cash drawer, touch keyboard &amp; offline SQLite.
                </p>
              </div>
              <a
                href={winUrl}
                target="_blank"
                rel="noreferrer"
                className="mt-5 inline-flex items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2.5 text-xs font-semibold text-white hover:bg-emerald-500"
              >
                <Download className="h-3.5 w-3.5" />
                Download FinovaPOS-Windows.exe
              </a>
            </div>

            <div className="flex flex-col justify-between rounded-xl border border-slate-800 bg-[#111827] p-6">
              <div>
                <Laptop className="h-6 w-6 text-emerald-400" />
                <h3 className="mt-4 text-base font-semibold text-white">Linux Desktop POS</h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                  Ubuntu / Debian / Fedora (x86_64). Single portable executable with CUPS + raw `/dev/usb/lp*` ESC/POS printing.
                </p>
              </div>
              <a
                href={linUrl}
                target="_blank"
                rel="noreferrer"
                className="mt-5 inline-flex items-center justify-center gap-2 rounded-lg border border-slate-700 bg-slate-800/70 px-4 py-2.5 text-xs font-semibold text-white hover:border-slate-500"
              >
                <Download className="h-3.5 w-3.5" />
                Download FinovaPOS-Linux
              </a>
            </div>

            <div className="flex flex-col justify-between rounded-xl border border-slate-800 bg-[#111827] p-6">
              <div>
                <Smartphone className="h-6 w-6 text-emerald-400" />
                <h3 className="mt-4 text-base font-semibold text-white">Android Store Companion</h3>
                <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                  Pair via QR code with your billing PC for wireless phone barcode scanning, live UPI QR customer display &amp; stock checks.
                </p>
              </div>
              {androidUrl ? (
                <a
                  href={androidUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="mt-5 inline-flex items-center justify-center gap-2 rounded-lg border border-slate-700 bg-slate-800/70 px-4 py-2.5 text-xs font-semibold text-white hover:border-slate-500"
                >
                  <Download className="h-3.5 w-3.5" />
                  Download Android APK
                </a>
              ) : (
                <Link
                  to="/setup-guide"
                  className="mt-5 inline-flex items-center justify-center gap-2 rounded-lg border border-slate-700 px-4 py-2.5 text-xs font-semibold text-slate-300 hover:border-slate-500 hover:text-white"
                >
                  <HardDrive className="h-3.5 w-3.5" />
                  Pairing &amp; Setup Guide
                </Link>
              )}
            </div>
          </div>
        </div>
      </section>

      {/* FAQ */}
      {faqs.length > 0 && (
        <section id="faq" className="border-t border-slate-800/80 py-16">
          <div className="mx-auto max-w-4xl px-5">
            <h2 className="text-2xl font-bold tracking-tight text-white">Frequently Asked Questions</h2>
            <div className="mt-6 divide-y divide-slate-800 border-y border-slate-800">
              {faqs.map((f, idx) => {
                const isOpen = openFaq === idx;
                return (
                  <div key={idx} className="py-4">
                    <button
                      type="button"
                      onClick={() => setOpenFaq(isOpen ? -1 : idx)}
                      className="flex w-full items-center justify-between gap-4 text-left text-sm font-semibold text-slate-100"
                    >
                      <span>{f.q}</span>
                      <ChevronDown className={`h-4 w-4 shrink-0 text-slate-400 transition-transform ${isOpen ? 'rotate-180' : ''}`} />
                    </button>
                    {isOpen && <p className="mt-2.5 text-sm leading-relaxed text-slate-400">{f.a}</p>}
                  </div>
                );
              })}
            </div>
          </div>
        </section>
      )}

      {/* FOOTER */}
      <footer className="border-t border-slate-800 py-10 text-xs text-slate-400">
        <div className="mx-auto flex max-w-6xl flex-col justify-between gap-4 px-5 sm:flex-row sm:items-center">
          <div className="flex items-center gap-2.5">
            <img src="/logo.png" alt="FinovaPOS" className="h-6 w-6 rounded" />
            <span className="font-semibold text-slate-200">{site?.company_legal_name || 'FinovaPOS'}</span>
            <span>· Single-Store Retail POS &amp; Inventory OS</span>
          </div>
          <div className="flex flex-wrap items-center gap-5">
            {site?.sales_phone && <span>Support: {site.sales_phone}</span>}
            {site?.sales_email && <span>{site.sales_email}</span>}
            <Link to="/setup-guide" className="hover:text-white">Setup Guide</Link>
            <Link to="/billing" className="hover:text-white">Customer Billing</Link>
            <span className="inline-flex items-center gap-1 text-emerald-400">
              <ShieldCheck className="h-3.5 w-3.5" /> Isolated Single-Store SaaS
            </span>
          </div>
        </div>
      </footer>
    </div>
  );
}
