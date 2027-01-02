import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { CheckCircle2, PhoneCall, Download, ArrowRight } from 'lucide-react';
import Navbar from '../components/Navbar';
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
      title: '1. Install FinovaPOS Desktop (Windows or Linux)',
      desc: 'Download FinovaPOS-Windows.exe or FinovaPOS-Linux, open the app, and sign in with your store owner email & password.',
    },
    {
      title: '2. Store Profile & Business Type',
      desc: 'Open Settings → Store Profile to configure Store Name, Business Type (Grocery, Supermarket, Apparel, Pharmacy, Electronics), Currency, GSTIN & UPI ID.',
    },
    {
      title: '3. Connect Thermal Printer, Barcode Scanner & Store App',
      desc: 'Open Settings → Printers & Hardware to select your 58/80mm thermal printer (or driverless ESC/POS) and scan the QR code from the FinovaPOS Store Companion App (Android).',
    },
    {
      title: '4. Activate Additional Counters (Up to 5 PCs)',
      desc: 'Go to Team & Roles → Active Counters, click Generate Activation Code, and enter the 6-digit code on Counter 2–5.',
    },
  ];

  return (
    <div className="min-h-screen bg-[#0B1120] text-slate-100">
      <Navbar brandName={site?.brand_name || 'FinovaPOS'} />
      <main className="mx-auto max-w-4xl px-5 py-14">
        <p className="text-xs font-semibold uppercase tracking-wider text-emerald-400">
          {ob.welcome_badge || 'SINGLE-STORE RETAIL OS'}
        </p>
        <h1 className="mt-2 text-3xl font-bold tracking-tight text-white">
          FinovaPOS Counter Setup Guide
        </h1>
        <p className="mt-3 max-w-2xl text-sm leading-relaxed text-slate-400">
          {ob.welcome_subtitle ||
            'Get your single-store billing counter, thermal printer, barcode scanner, and staff logins live in under 10 minutes.'}
        </p>

        <div className="mt-10 divide-y divide-slate-800 border-y border-slate-800">
          {steps.map((s, idx) => (
            <div key={idx} className="flex gap-4 py-6">
              <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-400" />
              <div>
                <h2 className="text-base font-semibold text-white">{s.title}</h2>
                <p className="mt-1.5 text-sm leading-relaxed text-slate-400">{s.desc}</p>
              </div>
            </div>
          ))}
        </div>

        <div className="mt-10 rounded-xl border border-slate-800 bg-[#111827] p-6">
          <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
            <div>
              <h3 className="flex items-center gap-2 text-base font-semibold text-white">
                <PhoneCall className="h-4 w-4 text-emerald-400" />
                {ob.video_setup_headline || 'Need Help? Free Live Video-Call Setup'}
              </h3>
              <p className="mt-1.5 text-sm text-slate-400">
                {ob.video_setup_message ||
                  'Our support engineers will configure your 58/80mm printer, barcode scanner, and opening stock over a live video call.'}
              </p>
              {(site?.sales_phone || site?.sales_email) && (
                <p className="mt-2 text-xs font-medium text-slate-300">
                  {site?.sales_phone && <span className="mr-4">Phone / WhatsApp: {site.sales_phone}</span>}
                  {site?.sales_email && <span>Email: {site.sales_email}</span>}
                </p>
              )}
            </div>
            <div className="flex shrink-0 gap-2.5">
              <Link
                to="/#download"
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 px-3.5 py-2 text-xs font-semibold text-slate-200 hover:border-slate-500"
              >
                <Download className="h-3.5 w-3.5" />
                Downloads
              </Link>
              <Link
                to="/signup"
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-500"
              >
                Start 30-Day Free Trial
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}
