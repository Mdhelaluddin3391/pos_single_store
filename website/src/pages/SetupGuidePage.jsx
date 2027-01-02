import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowRight,
  Check,
  ChevronDown,
  Copy,
  Download,
  PhoneCall,
  Printer,
  QrCode,
  ShieldCheck,
  Terminal,
} from 'lucide-react';
import Navbar from '../components/Navbar';
import Reveal from '../components/Reveal';
import { apiRequest } from '../lib/api';

const DEFAULT_WIN = 'https://github.com/Mdhelaluddin3391/pos_single_store/releases/latest/download/FinovaPOS-Windows.exe';
const DEFAULT_LIN = 'https://github.com/Mdhelaluddin3391/pos_single_store/releases/latest/download/FinovaPOS-Linux';

const CHAPTERS = [
  { id: 'step-1', num: '01', label: 'Install & sign in' },
  { id: 'step-2', num: '02', label: 'Store profile & GST' },
  { id: 'step-3', num: '03', label: 'Printers & cash drawer' },
  { id: 'step-4', num: '04', label: 'Android Store App' },
  { id: 'step-5', num: '05', label: 'Products, GRN & labels' },
  { id: 'step-6', num: '06', label: 'Counters 2–5 & shift close' },
  { id: 'step-7', num: '07', label: 'Shortcuts & troubleshooting' },
];

const SHORTCUTS = [
  ['F2', 'Apply bill or item discount (respects cashier cap & Manager PIN)'],
  ['F4', 'Hold current customer bill with optional 1-line note'],
  ['F8', 'Show dynamic UPI payment QR on screen / 2nd display / Store App'],
  ['F9', 'Toggle Pay Later credit mode for registered customers'],
  ['F11', 'Enter or exit full-screen counter kiosk mode'],
  ['F12', 'Complete payment, print 58/80mm thermal receipt & open cash drawer'],
  ['Ctrl + L', 'Quick cashier switch / lock screen without closing FinovaPOS'],
  ['Ctrl + T / M', 'Tile or maximize open module windows on desktop canvas'],
];

const TROUBLESHOOT = [
  {
    q: 'Thermal printer prints blank paper or does not feed',
    a: 'Thermal paper is coated on one side only. Flip the roll upside down and run Settings → Printers & Hardware → Print Test Receipt. If using a USB printer without an OS driver, switch Connection Mode to Driverless Direct USB (ESC/POS) and click Auto-Detect.',
  },
  {
    q: 'Cash drawer does not open automatically after printing a bill',
    a: 'Make sure the black RJ11 telephone-style cable from the cash drawer is plugged directly into the DK / RJ11 port on the back of your 58/80mm thermal receipt printer (never into the PC network port). Then enable Auto-Open Cash Drawer on Cash Payment inside Settings → Printers & Hardware.',
  },
  {
    q: 'USB barcode scanner scans digits into search, but does not add the item automatically',
    a: 'Every HID barcode gun ships with a "Add CR / Enter Suffix" configuration barcode in its printed manual. Scan that once so the scanner presses Enter automatically after each barcode — FinovaPOS will immediately add the item to the cart in under 1ms.',
  },
  {
    q: 'Shop internet goes down during rush hour',
    a: 'Keep scanning and printing normally. FinovaPOS automatically switches to its local SQLite product catalog and offline billing queue. The bottom taskbar pill shows Offline Queue (N) and syncs every bill cleanly to the cloud the moment internet returns.',
  },
  {
    q: 'Counter 2 asks for a 6-digit PC Activation Code',
    a: 'Each single-store plan includes up to 5 bound PCs. On Counter 1 (Owner/Manager login), open Team & Roles → Active Counters & Devices → Generate PC Activation Code. Enter that 6-digit code on Counter 2 within 10 minutes — staff can then log in with their own credentials.',
  },
  {
    q: 'How do we take and restore daily store backups?',
    a: 'Open Settings → Backup & System. You can download a complete encrypted backup snapshot anytime with one click, and automated nightly cloud snapshots run on the server.',
  },
];

function Figure({ src, alt, caption }) {
  return (
    <figure className="mt-6 overflow-hidden rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7]">
      <img
        src={src}
        alt={alt}
        loading="lazy"
        className="aspect-[16/9] w-full object-cover"
      />
      {caption && (
        <figcaption className="border-t border-[#1F1B16]/[0.08] px-5 py-3 text-[12.5px] text-[#5E554A]">
          {caption}
        </figcaption>
      )}
    </figure>
  );
}

function CodeBlock({ code }) {
  const [copied, setCopied] = useState(false);
  function copy() {
    navigator.clipboard?.writeText(code).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    });
  }
  return (
    <div className="mt-3 flex items-center justify-between gap-3 rounded-xl border border-[#1F1B16]/12 bg-[#1F1B16] px-4 py-3 font-mono-num text-[12.5px] text-[#EFE9DF]">
      <code className="overflow-x-auto whitespace-pre">{code}</code>
      <button
        type="button"
        onClick={copy}
        className="btn-tactile inline-flex shrink-0 items-center gap-1.5 rounded-md border border-white/15 px-2.5 py-1 text-[11px] text-[#EFE9DF] hover:bg-white/10"
      >
        {copied ? <Check className="h-3.5 w-3.5 text-[#4ADE80]" /> : <Copy className="h-3.5 w-3.5" />}
        {copied ? 'Copied' : 'Copy'}
      </button>
    </div>
  );
}

export default function SetupGuidePage() {
  const [site, setSite] = useState(null);
  const [osTab, setOsTab] = useState('windows');
  const [openFaq, setOpenFaq] = useState(0);
  const [activeId, setActiveId] = useState('step-1');

  useEffect(() => {
    apiRequest('/saas/site/')
      .then((d) => setSite(d.site))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const sections = CHAPTERS.map((c) => document.getElementById(c.id)).filter(Boolean);
    if (!sections.length || typeof IntersectionObserver === 'undefined') return;
    const obs = new IntersectionObserver(
      (entries) => {
        const vis = entries.find((e) => e.isIntersecting);
        if (vis?.target?.id) setActiveId(vis.target.id);
      },
      { rootMargin: '-18% 0px -65% 0px' },
    );
    sections.forEach((s) => obs.observe(s));
    return () => obs.disconnect();
  }, []);

  const winUrl = site?.downloads?.windows_exe || DEFAULT_WIN;
  const linUrl = site?.downloads?.linux_appimage || DEFAULT_LIN;
  const appVer = site?.desktop_app_version || '1.0.21';

  return (
    <div className="min-h-screen bg-[#F7F4EE] text-[#1F1B16]">
      <Navbar brandName={site?.brand_name || 'FinovaPOS'} />

      {/* Header */}
      <section className="border-b border-[#1F1B16]/[0.08] bg-[#FDFBF7]">
        <div className="mx-auto max-w-[1200px] px-6 py-14 sm:py-20">
          <div className="max-w-2xl">
            <p className="enter-rise enter-d1 text-[13px] font-medium text-[#15803D]">
              Complete counter setup manual · FinovaPOS v{appVer}
            </p>
            <h1 className="enter-rise enter-d2 font-display mt-3 text-[36px] font-normal leading-[1.08] tracking-[-0.025em] text-[#1F1B16] sm:text-[52px]">
              From fresh PC to live billing counter in ten minutes
            </h1>
            <p className="enter-rise enter-d3 mt-4 text-[16px] leading-[1.6] text-[#5E554A]">
              Step-by-step illustrated guide covering Windows and Linux installation, GST store setup, 58/80mm thermal printers, barcode sticker rolls, Android wireless scanning, and 5-counter PC activation.
            </p>
            <div className="enter-rise enter-d4 mt-7 flex flex-wrap items-center gap-3">
              <a
                href={winUrl}
                target="_blank"
                rel="noreferrer"
                className="btn-tactile inline-flex h-11 items-center gap-2 rounded-[10px] bg-[#1F1B16] px-4 text-[13.5px] font-medium text-[#FDFBF7] hover:bg-[#332D25]"
              >
                <Download className="h-4 w-4" strokeWidth={1.5} />
                Windows (.exe)
              </a>
              <a
                href={linUrl}
                target="_blank"
                rel="noreferrer"
                className="btn-tactile inline-flex h-11 items-center gap-2 rounded-[10px] border border-[#1F1B16]/16 bg-[#F7F4EE] px-4 text-[13.5px] font-medium text-[#1F1B16] hover:bg-[#EFE9DF]"
              >
                <Terminal className="h-4 w-4" strokeWidth={1.5} />
                Linux binary
              </a>
              <Link
                to="/signup"
                className="text-[13.5px] font-medium text-[#15803D] hover:underline sm:ml-2"
              >
                Need a 30-day free trial account first? →
              </Link>
            </div>
          </div>
        </div>
      </section>

      {/* Main 2-column guide: Sticky TOC (left) + Visual Steps (right) */}
      <div className="mx-auto grid max-w-[1200px] gap-12 px-6 py-14 lg:grid-cols-12">
        {/* Left Sticky Chapter Nav */}
        <aside className="hidden lg:col-span-3 lg:block">
          <div className="sticky top-24">
            <div className="text-[12px] font-medium text-[#7B7266]">On this page</div>
            <nav className="mt-3 space-y-1 border-l border-[#1F1B16]/[0.09] pl-3">
              {CHAPTERS.map((ch) => {
                const isAct = activeId === ch.id;
                return (
                  <a
                    key={ch.id}
                    href={`#${ch.id}`}
                    className={`flex items-center gap-2.5 rounded-md px-2.5 py-2 text-[13px] transition-colors ${
                      isAct
                        ? 'bg-[#EFE9DF] font-medium text-[#1F1B16]'
                        : 'text-[#5E554A] hover:text-[#1F1B16]'
                    }`}
                  >
                    <span className="font-mono-num text-[11px] text-[#7B7266]">{ch.num}</span>
                    <span>{ch.label}</span>
                  </a>
                );
              })}
            </nav>

            <div className="mt-8 rounded-xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-4 text-[12.5px]">
              <div className="font-medium text-[#1F1B16]">Prefer live video setup?</div>
              <p className="mt-1 leading-relaxed text-[#5E554A]">
                Our engineers configure your printer, barcode scanner, and first stock batch with you on a free call.
              </p>
              {site?.sales_phone && (
                <div className="font-mono-num mt-2.5 font-medium text-[#15803D]">{site.sales_phone}</div>
              )}
              <Link to="/billing" className="mt-2 inline-block font-medium text-[#1F1B16] hover:underline">
                Open support ticket →
              </Link>
            </div>
          </div>
        </aside>

        {/* Right Illustrated Manual Content */}
        <div className="space-y-20 lg:col-span-9">
          {/* STEP 01: INSTALL & SIGN IN */}
          <section id="step-1" className="scroll-mt-24">
            <Reveal>
              <div className="flex flex-wrap items-center justify-between gap-4">
                <div>
                  <span className="font-mono-num text-[12px] text-[#15803D]">Step 01</span>
                  <h2 className="font-display mt-1 text-[28px] font-normal text-[#1F1B16] sm:text-[34px]">
                    Install FinovaPOS Desktop and sign in
                  </h2>
                </div>

                {/* Sliding OS Switcher */}
                <div className="relative grid grid-cols-2 rounded-[10px] border border-[#1F1B16]/12 bg-[#EFE9DF] p-1 text-[12.5px] font-medium">
                  <span
                    className="pointer-events-none absolute bottom-1 top-1 w-[calc(50%-4px)] rounded-md bg-[#FDFBF7] shadow-[0_1px_2px_rgba(0,0,0,0.08)] transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]"
                    style={{ transform: osTab === 'windows' ? 'translateX(4px)' : 'translateX(calc(100% + 4px))' }}
                  />
                  <button type="button" onClick={() => setOsTab('windows')} className="relative z-10 px-3.5 py-1.5">
                    Windows 10 / 11
                  </button>
                  <button type="button" onClick={() => setOsTab('linux')} className="relative z-10 px-3.5 py-1.5">
                    Linux (Ubuntu / Debian)
                  </button>
                </div>
              </div>

              <Figure
                src="/setup-install.webp"
                alt="Counter computer running FinovaPOS beside a handheld USB barcode scanner on pale oak desk"
                caption="Counter 1 workstation: connect your USB barcode scanner directly to the PC — FinovaPOS detects HID barcode guns with zero driver installation."
              />

              {osTab === 'windows' ? (
                <ol className="mt-6 space-y-3.5 text-[14.5px] leading-[1.65] text-[#5E554A]">
                  <li className="flex gap-3">
                    <span className="font-mono-num mt-0.5 text-[12px] font-medium text-[#1F1B16]">1.1</span>
                    <span>
                      Download <strong className="font-medium text-[#1F1B16]">FinovaPOS-Windows.exe</strong> (64-bit portable installer, ~63 MB) from the Download button above.
                    </span>
                  </li>
                  <li className="flex gap-3">
                    <span className="font-mono-num mt-0.5 text-[12px] font-medium text-[#1F1B16]">1.2</span>
                    <span>
                      Double-click the file to launch. If Windows SmartScreen appears on first launch, click{' '}
                      <strong className="font-medium text-[#1F1B16]">More info → Run anyway</strong>. Pin the FinovaPOS icon to your Windows Taskbar for instant morning opening.
                    </span>
                  </li>
                  <li className="flex gap-3">
                    <span className="font-mono-num mt-0.5 text-[12px] font-medium text-[#1F1B16]">1.3</span>
                    <span>
                      Sign in with your <strong className="font-medium text-[#1F1B16]">Store Owner email/mobile and password</strong>. Counter 1 (`POS-001`) automatically binds to this PC and starts syncing your offline SQLite catalog.
                    </span>
                  </li>
                </ol>
              ) : (
                <div className="mt-6 space-y-3.5 text-[14.5px] leading-[1.65] text-[#5E554A]">
                  <p>
                    Download <strong className="font-medium text-[#1F1B16]">FinovaPOS-Linux</strong> and make it executable in one command:
                  </p>
                  <CodeBlock code={'chmod +x ~/Downloads/FinovaPOS-Linux\nmv ~/Downloads/FinovaPOS-Linux ~/.local/bin/FinovaPOS\n~/.local/bin/FinovaPOS'} />
                  <p className="text-[13.5px]">
                    For driverless direct USB thermal printing (`/dev/usb/lp0`), add your Linux user to the `lp` and `dialout` groups once (`sudo usermod -aG lp,dialout $USER`) and log back in.
                  </p>
                </div>
              )}
            </Reveal>
          </section>

          {/* STEP 02: STORE PROFILE & GST */}
          <section id="step-2" className="scroll-mt-24 border-t border-[#1F1B16]/[0.09] pt-14">
            <Reveal>
              <span className="font-mono-num text-[12px] text-[#15803D]">Step 02</span>
              <h2 className="font-display mt-1 text-[28px] font-normal text-[#1F1B16] sm:text-[34px]">
                Configure store profile, business type, and GST invoices
              </h2>
              <p className="mt-3 text-[15px] leading-[1.65] text-[#5E554A]">
                Open the <strong className="font-medium text-[#1F1B16]">Settings</strong> app from the FinovaPOS desktop canvas. All store rules live cleanly inside eight grouped sidebar sections and save with one button at the top right.
              </p>

              {/* Structured visual checklist card (replaces generic bullets) */}
              <div className="mt-6 overflow-hidden rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7]">
                <div className="flex items-center justify-between border-b border-[#1F1B16]/[0.08] bg-[#EFE9DF]/60 px-5 py-3 text-[12.5px] font-medium text-[#1F1B16]">
                  <span>Settings → Store Profile &amp; Compliance Checklist</span>
                  <span className="font-mono-num text-[11.5px] text-[#7B7266]">2 min</span>
                </div>
                <div className="divide-y divide-[#1F1B16]/[0.07]">
                  {[
                    ['Store Name, Logo & Address', 'Prints at the top of every 58/80mm thermal bill, A4 GST invoice, and Digital E-Bill link.'],
                    ['Business Type Preset', 'Choose Grocery, Supermarket, Apparel, Pharmacy, or Electronics — FinovaPOS automatically hides irrelevant tabs and enables the right workflows (like Batch/Expiry for Pharmacy or Hang-Tags for Apparel).'],
                    ['GSTIN, FSSAI / Drug License & Invoice Prefix', 'Set your GSTIN and short invoice series (e.g. BR-2627-). Indian financial year auto-resets cleanly every April 1.'],
                    ['Store UPI ID (VPA)', 'Enter your merchant UPI ID (e.g. mystore@okaxis) so POS automatically generates exact-amount dynamic UPI QR codes at checkout.'],
                    ['Country & Currency', 'Select India (₹ INR) or any supported international preset (USD, AED, GBP, SGD, etc.).'],
                  ].map(([k, v]) => (
                    <div key={k} className="grid gap-2 px-5 py-4 sm:grid-cols-12">
                      <div className="flex items-start gap-2 text-[13.5px] font-medium text-[#1F1B16] sm:col-span-4">
                        <Check className="mt-0.5 h-4 w-4 shrink-0 text-[#15803D]" strokeWidth={1.75} />
                        <span>{k}</span>
                      </div>
                      <div className="text-[13.5px] leading-relaxed text-[#5E554A] sm:col-span-8">{v}</div>
                    </div>
                  ))}
                </div>
              </div>
            </Reveal>
          </section>

          {/* STEP 03: PRINTERS & CASH DRAWER */}
          <section id="step-3" className="scroll-mt-24 border-t border-[#1F1B16]/[0.09] pt-14">
            <Reveal>
              <span className="font-mono-num text-[12px] text-[#15803D]">Step 03</span>
              <h2 className="font-display mt-1 text-[28px] font-normal text-[#1F1B16] sm:text-[34px]">
                Connect thermal receipt printer, barcode printer, and cash drawer
              </h2>
              <p className="mt-3 text-[15px] leading-[1.65] text-[#5E554A]">
                FinovaPOS supports both standard OS printer drivers and <strong className="font-medium text-[#1F1B16]">driverless raw ESC/POS, TSPL, and ZPL</strong> printing over USB or LAN Ethernet — compatible with Epson, TVS, Rugtek, Everycom, Xprinter, TSC, Zebra, and generic 58/80mm printers.
              </p>

              <Figure
                src="/setup-hardware.webp"
                alt="80mm thermal receipt printer, barcode sticker roll printer, and metal POS cash drawer with RJ11 cable on oak counter"
                caption="Plug the thermal printer and label printer into USB (or shop router LAN). Connect the cash drawer's RJ11 cable directly into the back port of the thermal receipt printer."
              />

              <div className="mt-6 grid gap-4 sm:grid-cols-3">
                {[
                  {
                    icon: Printer,
                    title: '1. Receipt printer (58 / 80mm)',
                    body: 'Go to Settings → Printers & Hardware. Pick your printer (or Auto-Detect USB/LAN IP:9100), select 58mm or 80mm width, and click Print Test Receipt.',
                  },
                  {
                    icon: QrCode,
                    title: '2. Barcode label printer',
                    body: 'Select your TSPL / ZPL thermal label printer (e.g. TSC TE244, TVS LP46) or choose A4 Sticker Sheet (24/40/65 labels per page) for regular office laser/inkjet printers.',
                  },
                  {
                    icon: ShieldCheck,
                    title: '3. Auto cash drawer kick',
                    body: 'Plug the drawer RJ11 wire into the receipt printer’s DK port. Toggle Open Drawer on Cash Payment ON and click Test Cash Drawer to verify instant pop.',
                  },
                ].map((c) => {
                  const Icon = c.icon;
                  return (
                    <div key={c.title} className="rounded-xl border border-[#1F1B16]/10 bg-[#FDFBF7] p-5">
                      <Icon className="h-4 w-4 text-[#15803D]" strokeWidth={1.5} />
                      <h3 className="mt-3 text-[14.5px] font-medium text-[#1F1B16]">{c.title}</h3>
                      <p className="mt-1.5 text-[13px] leading-relaxed text-[#5E554A]">{c.body}</p>
                    </div>
                  );
                })}
              </div>
            </Reveal>
          </section>

          {/* STEP 04: ANDROID STORE COMPANION APP */}
          <section id="step-4" className="scroll-mt-24 border-t border-[#1F1B16]/[0.09] pt-14">
            <Reveal>
              <span className="font-mono-num text-[12px] text-[#15803D]">Step 04</span>
              <h2 className="font-display mt-1 text-[28px] font-normal text-[#1F1B16] sm:text-[34px]">
                Pair your Android phone as a wireless scanner and UPI display
              </h2>
              <p className="mt-3 text-[15px] leading-[1.65] text-[#5E554A]">
                No need to buy an expensive wireless scanner or separate pole display on day one. Any Android phone running the <strong className="font-medium text-[#1F1B16]">FinovaPOS Store Companion App</strong> pairs with your counter in 5 seconds.
              </p>

              <Figure
                src="/setup-phone-pair.webp"
                alt="Android smartphone standing on pale oak counter stand beside thermal printer and product box"
                caption="Place a phone on a small counter stand to display exact-amount UPI QR codes and live bill totals to shoppers, or carry it down aisles to scan heavy items and receive GRN stock."
              />

              <ol className="mt-6 space-y-3 text-[14.5px] leading-[1.65] text-[#5E554A]">
                <li className="flex gap-3">
                  <span className="font-mono-num text-[12px] font-medium text-[#1F1B16]">4.1</span>
                  <span>On your desktop POS, open <strong className="font-medium text-[#1F1B16]">Settings → Printers &amp; Hardware → Pair Android Store App</strong> to show the live QR code.</span>
                </li>
                <li className="flex gap-3">
                  <span className="font-mono-num text-[12px] font-medium text-[#1F1B16]">4.2</span>
                  <span>Open <strong className="font-medium text-[#1F1B16]">FinovaPOS Store</strong> on your Android phone, tap <strong className="font-medium text-[#1F1B16]">Scan Pairing QR</strong>, and point the camera at the PC screen.</span>
                </li>
                <li className="flex gap-3">
                  <span className="font-mono-num text-[12px] font-medium text-[#1F1B16]">4.3</span>
                  <span>Test by scanning any packaged item with your phone camera — it appears live inside the counter billing cart over WebSocket immediately.</span>
                </li>
              </ol>
            </Reveal>
          </section>

          {/* STEP 05: PRODUCTS, GRN & STICKERS */}
          <section id="step-5" className="scroll-mt-24 border-t border-[#1F1B16]/[0.09] pt-14">
            <Reveal>
              <span className="font-mono-num text-[12px] text-[#15803D]">Step 05</span>
              <h2 className="font-display mt-1 text-[28px] font-normal text-[#1F1B16] sm:text-[34px]">
                Load products, opening stock (GRN), and print barcode stickers
              </h2>
              <p className="mt-3 text-[15px] leading-[1.65] text-[#5E554A]">
                FinovaPOS keeps catalog master data, selling prices, and batch stock cleanly separated so margins stay accurate:
              </p>

              <div className="mt-6 divide-y divide-[#1F1B16]/[0.09] rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7]">
                {[
                  [
                    '1. Add or Import Products',
                    'Open Products → Add Product (scan manufacturer EAN-13 barcode, enter Name, MRP, GST %, HSN) — or use Bulk & Export → Bulk Import CSV to load 1,000+ SKUs in seconds.',
                  ],
                  [
                    '2. Receive Opening Stock (GRN)',
                    'Open Inventory → Inbound / GRN Receive. Enter Supplier, Purchase Cost, MRP, Qty, and Expiry Date. FinovaPOS automatically tracks FIFO batch costs and alerts you before expiry.',
                  ],
                  [
                    '3. Loose & Bulk Items (kg / g / L)',
                    'Mark items like rice, pulses, or spices as Loose in Products → Loose & Bulk Items. At checkout, enter exact weight (e.g. 0.25 kg) or scan pre-packed weight stickers.',
                  ],
                  [
                    '4. Print Store Barcode Stickers',
                    'Open Barcode Studio to print shelf/product stickers (50×25mm, 38×25mm, Apparel Hang-Tags, Jewelry Micro-Tags, or A4 sticker sheets) with live visual preview before printing.',
                  ],
                ].map(([t, d]) => (
                  <div key={t} className="grid gap-2 px-5 py-4 sm:grid-cols-12">
                    <div className="text-[14px] font-medium text-[#1F1B16] sm:col-span-4">{t}</div>
                    <div className="text-[13.5px] leading-relaxed text-[#5E554A] sm:col-span-8">{d}</div>
                  </div>
                ))}
              </div>
            </Reveal>
          </section>

          {/* STEP 06: MULTI-COUNTER ACTIVATION & NIGHTLY SHIFT CLOSE */}
          <section id="step-6" className="scroll-mt-24 border-t border-[#1F1B16]/[0.09] pt-14">
            <Reveal>
              <span className="font-mono-num text-[12px] text-[#15803D]">Step 06</span>
              <h2 className="font-display mt-1 text-[28px] font-normal text-[#1F1B16] sm:text-[34px]">
                Activate Counters 2–5 and run nightly shift close
              </h2>
              <p className="mt-3 text-[15px] leading-[1.65] text-[#5E554A]">
                Every Single-Store subscription supports <strong className="font-medium text-[#1F1B16]">up to 5 simultaneous billing PCs</strong> without ever sharing your store owner password with staff.
              </p>

              <Figure
                src="/setup-multi-counter.webp"
                alt="Two side-by-side FinovaPOS retail checkout stations on a pale oak store counter"
                caption="Up to 5 billing PCs share one real-time store inventory, Pay Later credit ledger, and end-of-day cash audit."
              />

              <div className="mt-6 grid gap-5 md:grid-cols-2">
                {/* 6-Digit Activation Box */}
                <div className="rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7] p-6">
                  <div className="text-[13px] font-medium text-[#15803D]">Adding Counter 2, 3, 4, or 5</div>
                  <ol className="mt-3 space-y-2.5 text-[13.5px] leading-relaxed text-[#5E554A]">
                    <li>1. On Counter 1 (Owner/Manager), open <strong className="font-medium text-[#1F1B16]">Team &amp; Roles → Active Counters &amp; Devices</strong>.</li>
                    <li>2. Click <strong className="font-medium text-[#1F1B16]">Generate PC Activation Code</strong> (valid 10 minutes, single-use).</li>
                    <li>3. On the new counter PC, click <strong className="font-medium text-[#1F1B16]">Activate Store PC (Code)</strong> on the login screen and enter the 6 digits.</li>
                    <li>4. Your cashier now signs in with their own staff account and PIN limits.</li>
                  </ol>
                  <div className="mt-4 flex items-center justify-between rounded-lg border border-[#1F1B16]/10 bg-[#F7F4EE] px-4 py-2.5">
                    <span className="text-[12px] text-[#5E554A]">Sample activation code</span>
                    <span className="font-mono-num text-[16px] font-medium tracking-[0.2em] text-[#1F1B16]">614 591</span>
                  </div>
                </div>

                {/* Nightly Shift Close */}
                <div className="rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7] p-6">
                  <div className="text-[13px] font-medium text-[#15803D]">Nightly Shift Close &amp; 3-Tier Cashbook</div>
                  <ol className="mt-3 space-y-2.5 text-[13.5px] leading-relaxed text-[#5E554A]">
                    <li>1. At closing time, open <strong className="font-medium text-[#1F1B16]">Cash &amp; Finance → POS Shifts &amp; Register → Close Shift &amp; Z-Report</strong>.</li>
                    <li>2. Enter physical note counts (₹500, ₹200, ₹100, coins) — FinovaPOS flags any cash shortage or overage immediately.</li>
                    <li>3. Record <strong className="font-medium text-[#1F1B16]">Safe Drop</strong> (Drawer → Store Safe) and <strong className="font-medium text-[#1F1B16]">Cash → Bank</strong> deposits so every rupee is tracked across all three tiers.</li>
                    <li>4. Export <strong className="font-medium text-[#1F1B16]">GSTR-1</strong> or <strong className="font-medium text-[#1F1B16]">Tally Prime XML</strong> from Reports → CA Export Hub at month-end.</li>
                  </ol>
                </div>
              </div>
            </Reveal>
          </section>

          {/* STEP 07: KEYBOARD SHORTCUTS & TROUBLESHOOTING */}
          <section id="step-7" className="scroll-mt-24 border-t border-[#1F1B16]/[0.09] pt-14">
            <Reveal>
              <span className="font-mono-num text-[12px] text-[#15803D]">Step 07</span>
              <h2 className="font-display mt-1 text-[28px] font-normal text-[#1F1B16] sm:text-[34px]">
                Counter keyboard shortcuts &amp; quick troubleshooting
              </h2>

              <div className="mt-6 grid gap-3 sm:grid-cols-2">
                {SHORTCUTS.map(([key, desc]) => (
                  <div
                    key={key}
                    className="flex items-start gap-3 rounded-xl border border-[#1F1B16]/10 bg-[#FDFBF7] px-4 py-3.5"
                  >
                    <kbd className="keycap mt-0.5 shrink-0">{key}</kbd>
                    <span className="text-[13px] leading-snug text-[#5E554A]">{desc}</span>
                  </div>
                ))}
              </div>

              <h3 className="mt-10 text-[17px] font-medium text-[#1F1B16]">Common counter troubleshooting</h3>
              <div className="mt-4 divide-y divide-[#1F1B16]/[0.09] border-y border-[#1F1B16]/[0.09]">
                {TROUBLESHOOT.map((item, idx) => {
                  const isOpen = openFaq === idx;
                  return (
                    <div key={idx} className="py-4">
                      <button
                        type="button"
                        onClick={() => setOpenFaq(isOpen ? -1 : idx)}
                        className="flex w-full items-center justify-between gap-4 text-left text-[14.5px] font-medium text-[#1F1B16]"
                      >
                        <span>{item.q}</span>
                        <ChevronDown
                          className={`h-4 w-4 shrink-0 text-[#7B7266] transition-transform duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] ${
                            isOpen ? 'rotate-180' : ''
                          }`}
                          strokeWidth={1.5}
                        />
                      </button>
                      <div className="accordion-grid" data-open={isOpen ? 'true' : 'false'}>
                        <div>
                          <p className="pt-2.5 text-[13.5px] leading-[1.65] text-[#5E554A]">{item.a}</p>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>

              {/* Live Video Call Setup Footer Card */}
              <div className="mt-12 flex flex-col justify-between gap-6 rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7] p-7 sm:flex-row sm:items-center">
                <div>
                  <div className="flex items-center gap-2 text-[15px] font-medium text-[#1F1B16]">
                    <PhoneCall className="h-4 w-4 text-[#15803D]" strokeWidth={1.5} />
                    Need hands-on help? Book a free live video-call setup
                  </div>
                  <p className="mt-1.5 max-w-md text-[13.5px] leading-relaxed text-[#5E554A]">
                    Our onboarding engineers will connect your 58/80mm printer, barcode scanner, and first stock sheet over a live screen-share call.
                  </p>
                  {(site?.sales_phone || site?.sales_email) && (
                    <p className="font-mono-num mt-2 text-[12px] text-[#5E554A]">
                      {site?.sales_phone && <span className="mr-4">{site.sales_phone}</span>}
                      {site?.sales_email && <span>{site.sales_email}</span>}
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 gap-2.5">
                  <Link
                    to="/billing"
                    className="btn-tactile inline-flex h-10 items-center rounded-lg border border-[#1F1B16]/14 bg-[#F7F4EE] px-4 text-[13px] font-medium text-[#1F1B16]"
                  >
                    Billing &amp; support
                  </Link>
                  <Link
                    to="/signup"
                    className="btn-tactile inline-flex h-10 items-center gap-1.5 rounded-lg bg-[#1F1B16] px-4 text-[13px] font-medium text-[#FDFBF7]"
                  >
                    Start 30-day trial
                    <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.5} />
                  </Link>
                </div>
              </div>
            </Reveal>
          </section>
        </div>
      </div>
    </div>
  );
}
