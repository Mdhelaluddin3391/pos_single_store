const API_BASE = (import.meta.env.VITE_API_BASE || '/api').replace(/\/+$/, '');

export const BILLING_TOKEN_KEY = 'finova_billing_token';
export const PLATFORM_TOKEN_KEY = 'finova_platform_token';

export async function apiRequest(path, { method = 'GET', body, token } = {}) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (token) headers['Authorization'] = `Bearer ${token}`;

  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });

  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { raw: text };
  }

  if (!res.ok) {
    const msg =
      (data && (data.error || data.detail || data.message)) ||
      (typeof data === 'object' && data
        ? Object.entries(data)
            .map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(', ') : v}`)
            .join(' · ')
        : '') ||
      `Request failed (${res.status})`;
    const err = new Error(msg);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

export function fmtMoney(val, currency = 'INR') {
  const n = Number(val || 0);
  if (String(currency).toUpperCase() === 'USD') {
    return `$${n.toLocaleString('en-US', { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 })}`;
  }
  return `₹${n.toLocaleString('en-IN', { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 })}`;
}

export function loadRazorpayScript() {
  return new Promise((resolve, reject) => {
    if (window.Razorpay) return resolve(true);
    const script = document.createElement('script');
    script.src = 'https://checkout.razorpay.com/v1/checkout.js';
    script.async = true;
    script.onload = () => resolve(true);
    script.onerror = () => reject(new Error('Failed to load Razorpay Checkout SDK.'));
    document.body.appendChild(script);
  });
}

export function openReceiptHtml(path, token) {
  fetch(`${API_BASE}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
    .then((r) => r.text())
    .then((html) => {
      const win = window.open('', '_blank', 'width=860,height=720');
      if (win) {
        win.document.open();
        win.document.write(html);
        win.document.close();
      }
    })
    .catch(() => {});
}
