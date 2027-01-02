import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, Check, ChevronDown, Download, Laptop, Monitor, Smartphone } from 'lucide-react';
import Navbar from '../components/Navbar';
import Reveal from '../components/Reveal';
import InteractivePosPreview from '../components/InteractivePosPreview';
import { apiRequest, fmtMoney } from '../lib/api';

const DEFAULT_WIN = 'https://github.com/Mdhelaluddin3391/pos_single_store/releases/latest/download/FinovaPOS-Windows.exe';
const DEFAULT_LIN = 'https://github.com/Mdhelaluddin3391/pos_single_store/releases/latest/download/FinovaPOS-Linux';

const FALLBACK_MODULES = [
  {
    key: 'pos',
    category: 'Counter billing',
    title: 'Offline-first POS counter billing',
    summary:
      'Native desktop speed on Windows and Linux with barcode and loose-weight items, split Cash and UPI QR, Pay Later credit, 58/80mm thermal receipts, cash drawer kick, and local SQLite offline queue.',
  },
  {
    key: 'inventory',
    category: 'Inventory & GRN',
    title: 'Batch stock, purchase orders, and expiry alerts',
    summary:
      'Track purchase cost, MRP, selling price, FIFO stock batches, expiry sweeps, supplier PO QR verification, cycle count stocktakes, and optional rack/bin locations.',
  },
  {
    key: 'barcode',
    category: 'Labels & hardware',
    title: 'Barcode and price sticker studio',
    summary:
      'Print product stickers, apparel hang-tags, loose-weight labels, and pharmacy batch tags on TSPL/ZPL thermal rolls or A4 sheets with driverless USB and LAN output.',
  },
  {
    key: 'accounts',
    category: 'Cashbook & GST',
    title: '3-tier cashbook, Pay Later ledgers, and Tally exports',
    summary:
      'Track Cash Drawer, Store Safe, and Bank/UPI balances with POS shift Z-reports, expenses, payroll, stock ownership valuation, GSTR-1 exports, and Tally Prime XML.',
  },
  {
    key: 'store_app',
    category: 'Android companion',
    title: 'Phone barcode scanner and live customer QR',
    summary:
      'Pair any Android phone over QR to scan items directly into the counter cart, show live UPI payment QR codes to shoppers, and check shelf stock on the floor.',
  },
  {
    key: 'team',
    category: 'Multi-counter control',
    title: 'Up to 5 billing PCs per store with 6-digit activation',
    summary:
      'Activate Counter 2 to 5 with single-use 6-digit codes without sharing the owner password. Assign Cashier, Manager, Inventory, or Accountant roles with Manager PIN guardrails.',
  },
];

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
  const mainPlan = (data?.plans && data.plans[0]) || {
    code: 'OFFLINE_POS',
    name: 'Single-Store Retail POS',
    tagline: 'One store workspace · up to 5 simultaneous billing counters',
    price_monthly: 499,
    price_yearly: 4999,
    price_monthly_usd: 7,
    price_yearly_usd: 69,
    trial_days: 30,
    max_counters: 5,
    features_list: [
      '1 isolated single-store workspace',
      'Up to 5 simultaneous billing PCs (Windows & Linux)',
      'Offline SQLite billing queue with automatic sync',
      'Android Store Companion App for wireless scanning',
      'Barcode & sticker studio (TSPL, ZPL, ESC/POS, A4)',
      'Pay Later credit passbook & stock ownership valuation',
      'GSTR-1 CSV/Excel and Tally Prime XML exports',
      'Unlimited staff accounts with Manager PIN overrides',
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

  const modules = site?.modules?.length ? site.modules : FALLBACK_MODULES;
  const faqs = site?.faqs?.length ? site.faqs : [];
  const winUrl = site?.downloads?.windows_exe || DEFAULT_WIN;
  const linUrl = site?.downloads?.linux_appimage || DEFAULT_LIN;
  const androidUrl = site?.downloads?.android_store || '';
  const appVer = site?.desktop_app_version || '1.0.21';

  return (
    <div className="min-h-screen bg-[#F7F4EE] text-[#1F1B16]">
      <Navbar brandName={site?.brand_name || 'FinovaPOS'} />

      {/* SCENE HERO + OVERLAPPING INTERACTIVE POS WINDOW */}
      <section className="relative overflow-hidden border-b border-[#1F1B16]/[0.08]">
        {/* Full-bleed studio retail counter photograph blending into #F7F4EE on left & bottom */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 top-0 h-[560px] sm:h-[620px]"
        >
          <img
            src="/hero-counter.webp"
            alt="Matte black thermal receipt printer issuing paper receipt beside a handheld barcode scanner on a pale oak counter"
            fetchPriority="high"
            className="h-full w-full object-cover object-right"
          />
          <div
            className="absolute inset-0"
            style={{
              background:
                'linear-gradient(90deg, #F7F4EE 0%, #F7F4EE 44%, rgba(247,244,238,0.68) 64%, rgba(247,244,238,0.08) 100%)',
            }}
          />
          <div
            className="absolute inset-x-0 bottom-0 h-44"
            style={{
              background: 'linear-gradient(180deg, rgba(247,244,238,0) 0%, #F7F4EE 100%)',
            }}
          />
        </div>

        <div className="relative mx-auto max-w-[1200px] px-6 pb-20 pt-16 sm:pt-24">
          {/* Calm left-aligned editorial headline over open paper space */}
          <div className="max-w-[580px]">
            <p className="enter-rise enter-d1 text-[13px] font-medium text-[#15803D]">
              Single-store retail OS · Windows, Linux &amp; Android
            </p>
            <h1 className="enter-rise enter-d2 font-display mt-4 text-[40px] font-normal leading-[1.05] tracking-[-0.025em] text-[#1F1B16] sm:text-[60px]">
              Counter billing that never stops when the internet drops
            </h1>
            <p className="enter-rise enter-d3 mt-5 max-w-[520px] text-[17px] leading-[1.58] text-[#5E554A] sm:text-[18px]">
              Native desktop POS for one retail shop running up to five counters. Scan barcodes, weigh loose goods, print thermal receipts, track Pay Later dues, and export clean GST books.
            </p>

            <div className="enter-rise enter-d4 mt-8 flex flex-wrap items-center gap-3">
              <Link
                to="/signup"
                className="btn-tactile inline-flex h-12 items-center gap-2 rounded-[10px] bg-[#1F1B16] px-5 text-[14px] font-medium text-[#FDFBF7] hover:bg-[#332D25]"
              >
                Start 30-day free trial
                <ArrowRight className="h-4 w-4" strokeWidth={1.5} />
              </Link>
              <a
                href="#download"
                className="btn-tactile inline-flex h-12 items-center gap-2 rounded-[10px] border border-[#1F1B16]/16 bg-[#FDFBF7]/90 px-5 text-[14px] font-medium text-[#1F1B16] hover:border-[#1F1B16]/30 hover:bg-[#FDFBF7]"
              >
                <Download className="h-4 w-4" strokeWidth={1.5} />
                Download v{appVer}
              </a>
            </div>
          </div>

          {/* Interactive product preview rising from the lower hero */}
          <div className="enter-rise enter-d5 mt-14 sm:mt-16">
            <InteractivePosPreview />
          </div>
        </div>
      </section>

      {/* QUIET FACT STRIP */}
      <section className="border-b border-[#1F1B16]/[0.08] bg-[#FDFBF7]">
        <div className="mx-auto grid max-w-[1200px] grid-cols-2 divide-y divide-[#1F1B16]/[0.08] px-6 sm:grid-cols-4 sm:divide-x sm:divide-y-0">
          {[
            ['1 store', 'Dedicated isolated tenant'],
            ['Up to 5 PCs', '6-digit counter activation'],
            ['Offline SQLite', 'Zero internet billing pauses'],
            ['30-day trial', 'No card or auto-charge'],
          ].map(([fig, desc], i) => (
            <Reveal key={fig} delay={i * 45} className="py-6 sm:px-6 first:sm:pl-0 last:sm:pr-0">
              <div className="font-mono-num text-[22px] font-medium text-[#1F1B16]">{fig}</div>
              <div className="mt-1 text-[13px] text-[#5E554A]">{desc}</div>
            </Reveal>
          ))}
        </div>
      </section>

      {/* CAPABILITIES — ASYMMETRIC EDITORIAL LAYOUT (NOT 6 IDENTICAL BOXES) */}
      <section id="modules" className="mx-auto max-w-[1200px] px-6 py-20 sm:py-28">
        <Reveal>
          <div className="max-w-xl">
            <p className="text-[13px] font-medium text-[#15803D]">Built for one shop</p>
            <h2 className="font-display mt-3 text-[32px] font-normal leading-[1.12] tracking-[-0.02em] text-[#1F1B16] sm:text-[42px]">
              Every counter workflow in one desktop program, without multi-branch clutter
            </h2>
          </div>
        </Reveal>

        {/* Top row: 2 wider anchor capabilities */}
        <div className="mt-12 grid gap-6 lg:grid-cols-12">
          {modules.slice(0, 2).map((m, idx) => (
            <Reveal
              key={m.key || m.title}
              delay={idx * 60}
              className={`rounded-2xl border border-[#1F1B16]/[0.09] bg-[#FDFBF7] p-7 shadow-[0_1px_2px_rgba(0,0,0,0.04)] ${
                idx === 0 ? 'lg:col-span-7' : 'lg:col-span-5'
              }`}
            >
              <div className="text-[12px] font-medium text-[#7B7266]">{m.category}</div>
              <h3 className="mt-2.5 text-[20px] font-medium tracking-[-0.01em] text-[#1F1B16]">
                {m.title}
              </h3>
              <p className="mt-3 text-[15px] leading-[1.6] text-[#5E554A]">{m.summary}</p>
            </Reveal>
          ))}
        </div>

        {/* Bottom list: 4 crisp editorial ledger rows */}
        <div className="mt-8 divide-y divide-[#1F1B16]/[0.09] border-y border-[#1F1B16]/[0.09]">
          {modules.slice(2).map((m, idx) => (
            <Reveal key={m.key || m.title} delay={idx * 45}>
              <div className="grid gap-3 py-6 md:grid-cols-12 md:items-baseline">
                <div className="font-mono-num text-[12px] text-[#7B7266] md:col-span-2">
                  0{idx + 3} · {m.category}
                </div>
                <div className="text-[16px] font-medium text-[#1F1B16] md:col-span-4">
                  {m.title}
                </div>
                <div className="text-[14px] leading-[1.6] text-[#5E554A] md:col-span-6">
                  {m.summary}
                </div>
              </div>
            </Reveal>
          ))}
        </div>
      </section>

      {/* SINGLE-STORE PRICING — INDIA (RAZORPAY/UPI) & INTERNATIONAL (STRIPE) */}
      <section id="pricing" className="border-y border-[#1F1B16]/[0.08] bg-[#FDFBF7] py-20 sm:py-28">
        <div className="mx-auto max-w-[1040px] px-6">
          <Reveal>
            <div className="flex flex-col justify-between gap-6 sm:flex-row sm:items-end">
              <div>
                <p className="text-[13px] font-medium text-[#15803D]">Simple pricing</p>
                <h2 className="font-display mt-3 text-[32px] font-normal leading-[1.12] tracking-[-0.02em] text-[#1F1B16] sm:text-[42px]">
                  One plan for your entire store
                </h2>
              </div>

              <div className="flex flex-wrap items-center gap-3">
                {/* Sliding Currency Toggle */}
                <div className="relative grid grid-cols-2 rounded-[10px] border border-[#1F1B16]/12 bg-[#F7F4EE] p-1 text-[12.5px] font-medium">
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute bottom-1 top-1 w-[calc(50%-4px)] rounded-md bg-[#FDFBF7] shadow-[0_1px_2px_rgba(0,0,0,0.08)] transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]"
                    style={{ transform: currency === 'INR' ? 'translateX(4px)' : 'translateX(calc(100% + 4px))' }}
                  />
                  <button
                    type="button"
                    onClick={() => setCurrency('INR')}
                    className={`relative z-10 px-3.5 py-1.5 transition-colors ${currency === 'INR' ? 'text-[#1F1B16]' : 'text-[#5E554A]'}`}
                  >
                    India (₹ INR)
                  </button>
                  <button
                    type="button"
                    onClick={() => setCurrency('USD')}
                    className={`relative z-10 px-3.5 py-1.5 transition-colors ${currency === 'USD' ? 'text-[#1F1B16]' : 'text-[#5E554A]'}`}
                  >
                    Global ($ USD)
                  </button>
                </div>

                {/* Sliding Cycle Toggle */}
                <div className="relative grid grid-cols-2 rounded-[10px] border border-[#1F1B16]/12 bg-[#F7F4EE] p-1 text-[12.5px] font-medium">
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute bottom-1 top-1 w-[calc(50%-4px)] rounded-md bg-[#1F1B16] transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]"
                    style={{ transform: cycle === 'MONTHLY' ? 'translateX(4px)' : 'translateX(calc(100% + 4px))' }}
                  />
                  <button
                    type="button"
                    onClick={() => setCycle('MONTHLY')}
                    className={`relative z-10 px-3.5 py-1.5 transition-colors ${cycle === 'MONTHLY' ? 'text-[#FDFBF7]' : 'text-[#5E554A]'}`}
                  >
                    Monthly
                  </button>
                  <button
                    type="button"
                    onClick={() => setCycle('YEARLY')}
                    className={`relative z-10 px-3.5 py-1.5 transition-colors ${cycle === 'YEARLY' ? 'text-[#FDFBF7]' : 'text-[#5E554A]'}`}
                  >
                    Yearly
                  </button>
                </div>
              </div>
            </div>
          </Reveal>

          <Reveal delay={80}>
            <div className="mt-10 grid overflow-hidden rounded-2xl border border-[#1F1B16]/12 bg-[#F7F4EE] lg:grid-cols-12">
              <div className="flex flex-col justify-between bg-[#FDFBF7] p-8 lg:col-span-5 lg:border-r lg:border-[#1F1B16]/[0.09]">
                <div>
                  <div className="text-[13px] font-medium text-[#15803D]">
                    {mainPlan.name}
                  </div>
                  <div className="mt-5 flex items-baseline gap-2">
                    <span className="font-mono-num text-[44px] font-medium leading-none tracking-[-0.03em] text-[#1F1B16]">
                      {fmtMoney(price, currency)}
                    </span>
                    <span className="text-[14px] text-[#5E554A]">
                      / {cycle === 'YEARLY' ? 'year' : 'month'}
                    </span>
                  </div>
                  <p className="mt-3 text-[13.5px] leading-relaxed text-[#5E554A]">
                    Includes {mainPlan.trial_days || 30} days free with zero card required. Up to {mainPlan.max_counters || 5} billing PCs and unlimited staff accounts.
                  </p>
                </div>

                <div className="mt-8 space-y-2.5">
                  <Link
                    to={`/signup?currency=${currency}&cycle=${cycle}`}
                    className="btn-tactile flex h-11 w-full items-center justify-center gap-2 rounded-[10px] bg-[#1F1B16] text-[14px] font-medium text-[#FDFBF7] hover:bg-[#332D25]"
                  >
                    Start 30-day free trial
                    <ArrowRight className="h-4 w-4" strokeWidth={1.5} />
                  </Link>
                  <Link
                    to="/billing"
                    className="btn-tactile flex h-10 w-full items-center justify-center rounded-[10px] border border-[#1F1B16]/14 bg-[#FDFBF7] text-[13px] font-medium text-[#1F1B16] hover:bg-[#EFE9DF]/60"
                  >
                    Existing store? Pay or renew
                  </Link>
                </div>
              </div>

              <div className="flex flex-col justify-between p-8 lg:col-span-7">
                <div>
                  <div className="text-[13px] font-medium text-[#5E554A]">
                    Included in every single-store license
                  </div>
                  <ul className="mt-5 grid gap-3.5 sm:grid-cols-2">
                    {(mainPlan.features_list || []).map((feat, idx) => (
                      <li key={idx} className="flex items-start gap-2.5 text-[14px] text-[#1F1B16]">
                        <Check className="mt-0.5 h-4 w-4 shrink-0 text-[#15803D]" strokeWidth={1.75} />
                        <span>{feat}</span>
                      </li>
                    ))}
                  </ul>
                </div>

                <div className="mt-8 border-t border-[#1F1B16]/[0.09] pt-5 text-[12.5px] leading-relaxed text-[#5E554A]">
                  <span className="font-medium text-[#1F1B16]">Accepted payments:</span>{' '}
                  India via Razorpay (UPI, RuPay, Cards, Netbanking) or zero-fee Direct UPI/Bank transfer. International stores via Stripe (Visa, Mastercard, Amex, Apple Pay).
                </div>
              </div>
            </div>
          </Reveal>
        </div>
      </section>

      {/* DOWNLOADS */}
      <section id="download" className="mx-auto max-w-[1200px] px-6 py-20 sm:py-24">
        <Reveal>
          <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
            <div>
              <p className="text-[13px] font-medium text-[#15803D]">Desktop &amp; mobile installers</p>
              <h2 className="font-display mt-3 text-[32px] font-normal leading-[1.12] tracking-[-0.02em] text-[#1F1B16] sm:text-[40px]">
                Install FinovaPOS v{appVer} on your billing counter
              </h2>
            </div>
            <Link to="/setup-guide" className="text-[14px] font-medium text-[#15803D] hover:underline">
              Read counter setup guide →
            </Link>
          </div>
        </Reveal>

        <div className="mt-10 divide-y divide-[#1F1B16]/[0.09] rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7]">
          {[
            {
              icon: Monitor,
              name: 'Windows Desktop POS',
              meta: `Windows 10 / 11 (64-bit) · v${appVer}`,
              desc: 'Direct USB/LAN thermal & barcode printing, cash drawer kick, touch keyboard, and offline SQLite.',
              href: winUrl,
              cta: 'Download Windows (.exe)',
              primary: true,
            },
            {
              icon: Laptop,
              name: 'Linux Desktop POS',
              meta: `Ubuntu / Debian / Fedora x86_64 · v${appVer}`,
              desc: 'Single portable executable with CUPS + raw /dev/usb/lp* ESC/POS receipt & label output.',
              href: linUrl,
              cta: 'Download Linux binary',
              primary: false,
            },
            {
              icon: Smartphone,
              name: 'FinovaPOS Store Companion (Android)',
              meta: 'Android 10+ · QR counter pairing',
              desc: 'Wireless phone barcode scanner, live UPI QR customer display, quick stock check, and GRN receive.',
              href: androidUrl || '/setup-guide',
              cta: androidUrl ? 'Download Android APK' : 'Pairing instructions',
              external: Boolean(androidUrl),
              primary: false,
            },
          ].map((item, idx) => {
            const Icon = item.icon;
            return (
              <Reveal key={item.name} delay={idx * 50}>
                <div className="flex flex-col justify-between gap-4 p-6 sm:flex-row sm:items-center">
                  <div className="flex items-start gap-4">
                    <div className="mt-0.5 flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[#1F1B16]/10 bg-[#F7F4EE] text-[#5E554A]">
                      <Icon className="h-[18px] w-[18px]" strokeWidth={1.5} />
                    </div>
                    <div>
                      <div className="flex flex-wrap items-baseline gap-2.5">
                        <h3 className="text-[16px] font-medium text-[#1F1B16]">{item.name}</h3>
                        <span className="font-mono-num text-[12px] text-[#7B7266]">{item.meta}</span>
                      </div>
                      <p className="mt-1 max-w-xl text-[13.5px] text-[#5E554A]">{item.desc}</p>
                    </div>
                  </div>
                  {item.external === false ? (
                    <Link
                      to={item.href}
                      className="btn-tactile inline-flex h-10 shrink-0 items-center justify-center rounded-lg border border-[#1F1B16]/14 bg-[#F7F4EE] px-4 text-[13px] font-medium text-[#1F1B16] hover:bg-[#EFE9DF]"
                    >
                      {item.cta}
                    </Link>
                  ) : (
                    <a
                      href={item.href}
                      target="_blank"
                      rel="noreferrer"
                      className={`btn-tactile inline-flex h-10 shrink-0 items-center justify-center gap-2 rounded-lg px-4 text-[13px] font-medium ${
                        item.primary
                          ? 'bg-[#1F1B16] text-[#FDFBF7] hover:bg-[#332D25]'
                          : 'border border-[#1F1B16]/14 bg-[#F7F4EE] text-[#1F1B16] hover:bg-[#EFE9DF]'
                      }`}
                    >
                      <Download className="h-3.5 w-3.5" strokeWidth={1.5} />
                      {item.cta}
                    </a>
                  )}
                </div>
              </Reveal>
            );
          })}
        </div>
      </section>

      {/* QUESTIONS (SMOOTH ACCORDION) */}
      {faqs.length > 0 && (
        <section id="faq" className="border-t border-[#1F1B16]/[0.08] bg-[#FDFBF7] py-20">
          <div className="mx-auto max-w-[820px] px-6">
            <Reveal>
              <h2 className="font-display text-[32px] font-normal tracking-[-0.02em] text-[#1F1B16]">
                Common questions
              </h2>
            </Reveal>
            <div className="mt-8 divide-y divide-[#1F1B16]/[0.09] border-y border-[#1F1B16]/[0.09]">
              {faqs.map((f, idx) => {
                const isOpen = openFaq === idx;
                return (
                  <div key={idx} className="py-5">
                    <button
                      type="button"
                      onClick={() => setOpenFaq(isOpen ? -1 : idx)}
                      className="flex w-full items-center justify-between gap-4 text-left text-[15px] font-medium text-[#1F1B16]"
                    >
                      <span>{f.q}</span>
                      <ChevronDown
                        className={`h-4 w-4 shrink-0 text-[#7B7266] transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] ${
                          isOpen ? 'rotate-180' : ''
                        }`}
                        strokeWidth={1.5}
                      />
                    </button>
                    <div className="accordion-grid" data-open={isOpen ? 'true' : 'false'}>
                      <div>
                        <p className="pt-3 text-[14px] leading-[1.65] text-[#5E554A]">{f.a}</p>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </section>
      )}

      {/* FOOTER */}
      <footer className="border-t border-[#1F1B16]/[0.08] py-10 text-[13px] text-[#5E554A]">
        <div className="mx-auto flex max-w-[1200px] flex-col justify-between gap-4 px-6 sm:flex-row sm:items-center">
          <div className="flex items-center gap-2.5">
            <img src="/logo.png" alt="FinovaPOS" className="h-5 w-5 rounded" />
            <span className="font-medium text-[#1F1B16]">{site?.company_legal_name || 'FinovaPOS'}</span>
            <span className="text-[#7B7266]">· Single-store retail POS &amp; inventory</span>
          </div>
          <div className="flex flex-wrap items-center gap-6">
            {site?.sales_phone && <span>Support {site.sales_phone}</span>}
            {site?.sales_email && <span>{site.sales_email}</span>}
            <Link to="/setup-guide" className="hover:text-[#1F1B16]">Setup guide</Link>
            <Link to="/billing" className="hover:text-[#1F1B16]">Customer billing</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}
