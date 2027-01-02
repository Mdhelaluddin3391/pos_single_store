import React, { useEffect, useState } from 'react';
import { Minus, Plus, Printer, ScanBarcode, RotateCcw } from 'lucide-react';

const INITIAL_ITEMS = [
  { id: 1, name: 'Aashirvaad Shudh Chakki Atta, 5 kg', gtin: '8901725121143', qty: 1, unit: 'pkt', rate: 268 },
  { id: 2, name: 'Amul Taaza Toned Milk, 1 L', gtin: '8901262150217', qty: 2, unit: 'L', rate: 54 },
  { id: 3, name: 'Toor Dal Loose (Scale PLU 0014)', gtin: '2000014007504', qty: 0.75, unit: 'kg', rate: 164 },
];

const EXTRA_SCANS = [
  { id: 4, name: 'Tata Iodised Salt, 1 kg', gtin: '8904043901015', qty: 1, unit: 'pkt', rate: 28 },
  { id: 5, name: 'Surf Excel Quick Wash, 1 kg', gtin: '8901030865411', qty: 1, unit: 'pkt', rate: 195 },
  { id: 6, name: 'Fortune Sunlite Refined Oil, 1 L', gtin: '8906007280123', qty: 1, unit: 'L', rate: 142 },
];

function useTweenNumber(target) {
  const [val, setVal] = useState(target);
  useEffect(() => {
    const start = val;
    const diff = target - start;
    if (Math.abs(diff) < 0.01) return;
    let raf = 0;
    const t0 = performance.now();
    const dur = 260;
    const tick = (now) => {
      const p = Math.min(1, (now - t0) / dur);
      const ease = 1 - Math.pow(1 - p, 3);
      setVal(start + diff * ease);
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [target]);
  return val;
}

export default function InteractivePosPreview() {
  const [items, setItems] = useState(INITIAL_ITEMS);
  const [scanIdx, setScanIdx] = useState(0);
  const [lastScannedId, setLastScannedId] = useState(null);
  const [payMode, setPayMode] = useState('UPI');
  const [printed, setPrinted] = useState(false);

  const subtotal = items.reduce((s, it) => s + it.qty * it.rate, 0);
  const gst = subtotal * 0.05;
  const total = Math.round(subtotal);
  const tweenTotal = useTweenNumber(total);

  function scanSample() {
    const next = EXTRA_SCANS[scanIdx % EXTRA_SCANS.length];
    setScanIdx((n) => n + 1);
    setPrinted(false);
    setItems((prev) => {
      const exists = prev.find((p) => p.id === next.id);
      if (exists) {
        return prev.map((p) => (p.id === next.id ? { ...p, qty: +(p.qty + 1).toFixed(2) } : p));
      }
      return [{ ...next }, ...prev];
    });
    setLastScannedId(next.id);
  }

  function adjustQty(id, delta) {
    setPrinted(false);
    setItems((prev) =>
      prev
        .map((it) => {
          if (it.id !== id) return it;
          const step = it.unit === 'kg' ? 0.25 : 1;
          const nq = +(it.qty + delta * step).toFixed(2);
          return nq > 0 ? { ...it, qty: nq } : null;
        })
        .filter(Boolean),
    );
  }

  function resetDemo() {
    setItems(INITIAL_ITEMS);
    setScanIdx(0);
    setLastScannedId(null);
    setPrinted(false);
  }

  return (
    <div className="overflow-hidden rounded-[18px] border border-[#1F1B16]/14 bg-[#FDFBF7] shadow-[0_24px_60px_rgba(31,27,22,0.10)]">
      {/* Native window chrome */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1F1B16]/[0.08] bg-[#EFE9DF]/70 px-5 py-3">
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full bg-[#1F1B16]/20" />
            <span className="h-2.5 w-2.5 rounded-full bg-[#1F1B16]/20" />
            <span className="h-2.5 w-2.5 rounded-full bg-[#1F1B16]/20" />
          </div>
          <span className="text-[13px] font-medium text-[#1F1B16]">
            FinovaPOS — Counter 1
          </span>
          <span className="hidden text-[12px] text-[#7B7266] sm:inline">
            Offline SQLite synced · 80mm ESC/POS ready
          </span>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={scanSample}
            className="btn-tactile inline-flex h-8 items-center gap-1.5 rounded-md bg-[#15803D] px-3 text-[12px] font-medium text-[#FDFBF7] hover:bg-[#166534]"
          >
            <ScanBarcode className="h-3.5 w-3.5" strokeWidth={1.5} />
            Scan sample item
          </button>
          <button
            type="button"
            onClick={resetDemo}
            title="Reset sample cart"
            className="btn-tactile inline-flex h-8 w-8 items-center justify-center rounded-md border border-[#1F1B16]/12 bg-[#FDFBF7] text-[#5E554A] hover:text-[#1F1B16]"
          >
            <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.5} />
          </button>
        </div>
      </div>

      {/* Main split: Counter Cart (left) + Live Thermal Paper Receipt (right) */}
      <div className="grid lg:grid-cols-12">
        {/* Left: Active Billing Cart */}
        <div className="flex flex-col justify-between p-5 sm:p-6 lg:col-span-8">
          <div>
            <div className="flex items-center justify-between border-b border-[#1F1B16]/[0.08] pb-3 text-[12px] text-[#7B7266]">
              <span>Current bill ({items.length} items)</span>
              <span className="font-mono-num">INV-2026-0418</span>
            </div>

            <div className="divide-y divide-[#1F1B16]/[0.07]">
              {items.map((it) => {
                const lineTot = it.qty * it.rate;
                const isNew = it.id === lastScannedId;
                return (
                  <div
                    key={`${it.id}-${it.qty}`}
                    className={`flex items-center justify-between gap-4 py-3.5 ${isNew ? 'receipt-line-enter' : ''}`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[14px] font-medium text-[#1F1B16]">{it.name}</div>
                      <div className="mt-0.5 flex items-center gap-2 font-mono-num text-[11.5px] text-[#7B7266]">
                        <span>{it.gtin}</span>
                        <span>·</span>
                        <span>₹{it.rate}/{it.unit}</span>
                      </div>
                    </div>

                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => adjustQty(it.id, -1)}
                        aria-label="Decrease quantity"
                        className="btn-tactile flex h-7 w-7 items-center justify-center rounded-md border border-[#1F1B16]/12 bg-[#F7F4EE] text-[#5E554A] hover:text-[#1F1B16]"
                      >
                        <Minus className="h-3 w-3" strokeWidth={1.5} />
                      </button>
                      <span className="w-14 text-center font-mono-num text-[13px] font-medium text-[#1F1B16]">
                        {it.qty} {it.unit}
                      </span>
                      <button
                        type="button"
                        onClick={() => adjustQty(it.id, 1)}
                        aria-label="Increase quantity"
                        className="btn-tactile flex h-7 w-7 items-center justify-center rounded-md border border-[#1F1B16]/12 bg-[#F7F4EE] text-[#5E554A] hover:text-[#1F1B16]"
                      >
                        <Plus className="h-3 w-3" strokeWidth={1.5} />
                      </button>
                    </div>

                    <div className="w-20 text-right font-mono-num text-[14px] font-medium text-[#1F1B16]">
                      ₹{lineTot.toFixed(2)}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Payment bar + signature keycap strip */}
          <div className="mt-6 border-t border-[#1F1B16]/[0.08] pt-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="inline-flex rounded-lg border border-[#1F1B16]/10 bg-[#F7F4EE] p-1 text-[12px]">
                {['UPI', 'Cash', 'Split', 'Pay Later'].map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setPayMode(m)}
                    className={`rounded-md px-3 py-1.5 font-medium transition-colors duration-150 ${
                      payMode === m
                        ? 'bg-[#FDFBF7] text-[#1F1B16] shadow-[0_1px_2px_rgba(0,0,0,0.06)]'
                        : 'text-[#5E554A] hover:text-[#1F1B16]'
                    }`}
                  >
                    {m}
                  </button>
                ))}
              </div>

              <div className="flex items-center gap-4">
                <div className="text-right">
                  <div className="text-[11px] text-[#7B7266]">Net payable</div>
                  <div className="font-mono-num text-[24px] font-medium leading-tight text-[#1F1B16]">
                    ₹{tweenTotal.toFixed(2)}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setPrinted(true)}
                  className="btn-tactile inline-flex h-10 items-center gap-2 rounded-lg bg-[#1F1B16] px-4 text-[13px] font-medium text-[#FDFBF7] hover:bg-[#332D25]"
                >
                  <Printer className="h-4 w-4" strokeWidth={1.5} />
                  {printed ? 'Receipt printed' : 'Print & pay'}
                </button>
              </div>
            </div>

            <div className="mt-4 hidden flex-wrap items-center gap-4 text-[11.5px] text-[#7B7266] sm:flex">
              <span className="inline-flex items-center gap-1.5"><kbd className="keycap">F2</kbd> Discount</span>
              <span className="inline-flex items-center gap-1.5"><kbd className="keycap">F4</kbd> Hold bill</span>
              <span className="inline-flex items-center gap-1.5"><kbd className="keycap">F8</kbd> Show UPI QR</span>
              <span className="inline-flex items-center gap-1.5"><kbd className="keycap">F12</kbd> Print &amp; kick drawer</span>
            </div>
          </div>
        </div>

        {/* Right: Physical 80mm Thermal Paper Receipt Moment */}
        <div className="border-t border-[#1F1B16]/[0.08] bg-[#EFE9DF]/55 p-5 sm:p-6 lg:col-span-4 lg:border-l lg:border-t-0">
          <div className="mx-auto max-w-[290px]">
            <div className="rounded-t-md border border-b-0 border-[#1F1B16]/12 bg-[#FDFBF7] px-4 pb-4 pt-5 font-mono-num text-[11px] leading-relaxed text-[#1F1B16] shadow-[0_8px_20px_rgba(31,27,22,0.06)]">
              <div className="text-center">
                <div className="text-[12.5px] font-semibold tracking-tight">SHARMA PROVISION STORE</div>
                <div className="text-[10px] text-[#7B7266]">GSTIN 27AABCS1429B1Z5 · Counter 1</div>
              </div>
              <div className="my-2.5 border-t border-dashed border-[#1F1B16]/25" />
              <div className="flex justify-between text-[10px] text-[#5E554A]">
                <span>Bill #0418</span>
                <span>Mode: {payMode}</span>
              </div>
              <div className="my-2 border-t border-dashed border-[#1F1B16]/25" />
              <div className="space-y-1.5">
                {items.map((it) => (
                  <div key={it.id} className="flex justify-between gap-2">
                    <span className="truncate">
                      {it.qty}× {it.name.split(',')[0]}
                    </span>
                    <span className="shrink-0">₹{(it.qty * it.rate).toFixed(2)}</span>
                  </div>
                ))}
              </div>
              <div className="my-2.5 border-t border-dashed border-[#1F1B16]/25" />
              <div className="flex justify-between text-[10.5px] text-[#5E554A]">
                <span>CGST + SGST (incl.)</span>
                <span>₹{gst.toFixed(2)}</span>
              </div>
              <div className="mt-1 flex justify-between text-[13px] font-semibold text-[#1F1B16]">
                <span>TOTAL</span>
                <span>₹{total.toFixed(2)}</span>
              </div>
              <div className="mt-3 text-center text-[10px] text-[#7B7266]">
                {printed ? 'Thermal cut · Cash drawer opened' : '80mm ESC/POS live preview'}
              </div>
            </div>
            <div className="receipt-edge-bottom w-full" />
          </div>
        </div>
      </div>
    </div>
  );
}
