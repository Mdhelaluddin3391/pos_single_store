import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, Download, PhoneCall } from 'lucide-react';
import Navbar from '../components/Navbar';
import Reveal from '../components/Reveal';
import { apiRequest } from '../lib/api';

export default function SetupGuidePage() {
  const [site, setSite] = useState(null);

  useEffect(() => {
    apiRequest('/saas/site/')
      .then((d) => setSite(d.site))
      .catch(() => {});
  }, []);

  const ob = site?.onboarding_config || {};
  const steps = ob.quick_steps || [
    {
      title: '1. Install FinovaPOS Desktop',
      desc: 'Download FinovaPOS-Windows.exe or FinovaPOS-Linux, open the app, and sign in with your store owner email and password.',
    },
    {
      title: '2. Configure store profile and tax',
      desc: 'Open Settings → Store Profile to set Store Name, Business Type, Currency, GSTIN, invoice prefix, and UPI ID.',
    },
    {
      title: '3. Connect receipt printer and barcode scanner',
      desc: 'Open Settings → Printers & Hardware to choose your 58/80mm thermal printer (or driverless ESC/POS) and scan the QR code from the Android Store Companion App.',
    },
    {
      title: '4. Activate counters 2 through 5',
      desc: 'Open Team & Roles → Active Counters, generate a single-use 6-digit PC Activation Code, and enter it on each counter PC.',
    },
  ];

  return (
    <div className="min-h-screen bg-[#F7F4EE] text-[#1F1B16]">
      <Navbar brandName={site?.brand_name || 'FinovaPOS'} />
      <main className="mx-auto max-w-[820px] px-6 py-16">
        <div className="enter-rise">
          <p className="text-[13px] font-medium text-[#15803D]">Counter onboarding manual</p>
          <h1 className="font-display mt-3 text-[36px] font-normal leading-[1.1] tracking-[-0.02em] text-[#1F1B16] sm:text-[46px]">
            Set up your first counter in ten minutes
          </h1>
          <p className="mt-4 max-w-2xl text-[15px] leading-[1.6] text-[#5E554A]">
            {ob.welcome_subtitle ||
              'Connect your 58/80mm thermal printer, USB or phone barcode scanner, opening stock, and cashier seats cleanly.'}
          </p>
        </div>

        <div className="mt-12 divide-y divide-[#1F1B16]/[0.09] border-y border-[#1F1B16]/[0.09]">
          {steps.map((s, idx) => (
            <Reveal key={idx} delay={idx * 50} className="grid gap-3 py-7 sm:grid-cols-12">
              <div className="font-mono-num text-[12px] text-[#7B7266] sm:col-span-2">
                Step 0{idx + 1}
              </div>
              <div className="sm:col-span-10">
                <h2 className="text-[17px] font-medium text-[#1F1B16]">{s.title.replace(/^\d+\.\s*/, '')}</h2>
                <p className="mt-2 text-[14.5px] leading-[1.65] text-[#5E554A]">{s.desc}</p>
              </div>
            </Reveal>
          ))}
        </div>

        <Reveal delay={120}>
          <div className="mt-12 flex flex-col justify-between gap-6 rounded-2xl border border-[#1F1B16]/12 bg-[#FDFBF7] p-7 sm:flex-row sm:items-center">
            <div>
              <div className="flex items-center gap-2 text-[15px] font-medium text-[#1F1B16]">
                <PhoneCall className="h-4 w-4 text-[#15803D]" strokeWidth={1.5} />
                Free live video-call setup
              </div>
              <p className="mt-1.5 max-w-md text-[13.5px] leading-relaxed text-[#5E554A]">
                {ob.video_setup_message ||
                  'Our onboarding team can configure your thermal printer, barcode scanner, and opening stock over a live call.'}
              </p>
              {(site?.sales_phone || site?.sales_email) && (
                <p className="mt-2 font-mono-num text-[12px] text-[#5E554A]">
                  {site?.sales_phone && <span className="mr-4">{site.sales_phone}</span>}
                  {site?.sales_email && <span>{site.sales_email}</span>}
                </p>
              )}
            </div>
            <div className="flex shrink-0 gap-2.5">
              <Link
                to="/#download"
                className="btn-tactile inline-flex h-10 items-center gap-1.5 rounded-lg border border-[#1F1B16]/14 bg-[#F7F4EE] px-4 text-[13px] font-medium text-[#1F1B16]"
              >
                <Download className="h-3.5 w-3.5" strokeWidth={1.5} />
                Downloads
              </Link>
              <Link
                to="/signup"
                className="btn-tactile inline-flex h-10 items-center gap-1.5 rounded-lg bg-[#1F1B16] px-4 text-[13px] font-medium text-[#FDFBF7]"
              >
                Start free trial
                <ArrowRight className="h-3.5 w-3.5" strokeWidth={1.5} />
              </Link>
            </div>
          </div>
        </Reveal>
      </main>
    </div>
  );
}
