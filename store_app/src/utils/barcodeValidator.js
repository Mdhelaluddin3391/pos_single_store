/**
 * Barcode Validation and Optical Stabilization Utility
 * 
 * Provides industry-standard GS1 Modulo-10 checksum validation,
 * optical noise rejection, truncated scan filtering, and
 * temporal multi-frame consensus debouncing.
 * 
 * Zero external dependencies. Designed for 60 FPS mobile camera pipelines.
 */

/**
 * Calculates GS1 Modulo-10 check digit for any numeric string.
 * Used for GTIN-8 (EAN-8), GTIN-12 (UPC-A), GTIN-13 (EAN-13), and GTIN-14 (ITF-14).
 * 
 * Algorithm:
 * Starting from the rightmost data digit and moving leftwards,
 * alternate multiplying by 3 and 1.
 * Sum the products, find the remainder modulo 10,
 * and subtract from 10 (modulo 10).
 * 
 * @param {string} numberStr - Numeric string without the check digit
 * @returns {number} The calculated check digit (0-9), or -1 if invalid
 */
export function calculateGs1CheckDigit(numberStr) {
  if (typeof numberStr !== 'string' || numberStr.length === 0) return -1;
  let total = 0;
  let weight = 3;
  for (let i = numberStr.length - 1; i >= 0; i--) {
    const code = numberStr.charCodeAt(i);
    if (code < 48 || code > 57) return -1; // Non-digit
    total += (code - 48) * weight;
    weight = weight === 3 ? 1 : 3;
  }
  return (10 - (total % 10)) % 10;
}

/**
 * Validates if a barcode string conforms to GS1 standards with a correct Modulo-10 check digit.
 * Supported lengths: 8 (EAN-8), 12 (UPC-A), 13 (EAN-13), 14 (ITF-14).
 * 
 * @param {string} barcode - Full barcode string including check digit
 * @returns {boolean} True if barcode is a mathematically valid GS1 GTIN
 */
export function isValidGs1Barcode(barcode) {
  if (typeof barcode !== 'string') return false;
  const s = barcode.trim();
  const len = s.length;
  if (len !== 8 && len !== 12 && len !== 13 && len !== 14) {
    return false;
  }
  // Must be strictly numeric
  for (let i = 0; i < len; i++) {
    const code = s.charCodeAt(i);
    if (code < 48 || code > 57) return false;
  }
  const data = s.slice(0, len - 1);
  const expectedCheck = s.charCodeAt(len - 1) - 48;
  return calculateGs1CheckDigit(data) === expectedCheck;
}

/**
 * Detects if a barcode string is likely a truncated / partial optical scan
 * of an EAN or UPC barcode (e.g. 7 digits or 11 digits read at an angle).
 * 
 * @param {string} barcode
 * @returns {boolean}
 */
export function isTruncatedGtinCandidate(barcode) {
  if (typeof barcode !== 'string') return false;
  const s = barcode.trim();
  // ExiDash internal 10-digit store barcodes (1000000001..1000999999) are valid store SKUs
  if (/^1000\d{6}$/.test(s)) {
    return false;
  }
  // Pure digits with 7, 10, or 11 length are almost always truncated reads of 8, 12, or 13 digit barcodes
  if (/^\d{7}$|^\d{10}$|^\d{11}$/.test(s)) {
    return true;
  }
  return false;
}

/**
 * Checks for obvious optical sensor noise, reflections, and camera glitches.
 * 
 * @param {string} barcode
 * @returns {boolean} True if suspicious noise
 */
export function isSuspiciousOpticalNoise(barcode) {
  if (typeof barcode !== 'string') return true;
  const s = barcode.trim();
  if (s.length < 4) return true;

  // Single character repeated (e.g., '00000000', '11111111', '--------')
  const firstChar = s.charAt(0);
  let allSame = true;
  for (let i = 1; i < s.length; i++) {
    if (s.charAt(i) !== firstChar) {
      allSame = false;
      break;
    }
  }
  if (allSame) return true;

  return false;
}

/**
 * Cleans and strips control characters, carriage returns, and extra whitespace.
 * 
 * @param {any} rawInput - Raw event object or string
 * @returns {string} Sanitized string
 */
export function cleanRawBarcode(rawInput) {
  let raw = '';
  if (typeof rawInput === 'string') {
    raw = rawInput;
  } else if (rawInput && typeof rawInput === 'object') {
    raw = rawInput.data || rawInput.rawValue || rawInput.value || '';
  }
  if (typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  // Preserve spaces inside JSON pairing QR payloads (e.g. {"counter":"Counter 1"})
  if (trimmed.startsWith('{') && trimmed.endsWith('}')) {
    return trimmed.replace(/[\r\n\t\x00-\x1f\x7f-\x9f]/g, '');
  }
  return trimmed.replace(/[\r\n\t\x00-\x1f\x7f-\x9f\s]/g, '').trim();
}

/**
 * Comprehensive barcode evaluation and classification.
 * 
 * @param {any} rawInput
 * @returns {{
 *   isValid: boolean,
 *   cleanCode: string,
 *   type: 'GS1_GTIN' | 'QR_OR_URL' | 'ALPHANUMERIC_SKU' | 'INTERNAL_CODE' | 'INVALID',
 *   errorReason?: string,
 *   isGs1: boolean
 * }}
 */
export function validateBarcode(rawInput) {
  const cleanCode = cleanRawBarcode(rawInput);

  if (!cleanCode) {
    return { isValid: false, cleanCode: '', type: 'INVALID', errorReason: 'EMPTY_INPUT', isGs1: false };
  }

  if (isSuspiciousOpticalNoise(cleanCode)) {
    return { isValid: false, cleanCode, type: 'INVALID', errorReason: 'OPTICAL_NOISE', isGs1: false };
  }

  if (isTruncatedGtinCandidate(cleanCode)) {
    return { isValid: false, cleanCode, type: 'INVALID', errorReason: 'TRUNCATED_GTIN_READ', isGs1: false };
  }

  const isPureDigits = /^\d+$/.test(cleanCode);
  const len = cleanCode.length;

  // Check if string matches standard GS1 retail barcode lengths (8, 12, 13, 14 digits)
  if (isPureDigits && (len === 8 || len === 12 || len === 13 || len === 14)) {
    if (isValidGs1Barcode(cleanCode)) {
      return { isValid: true, cleanCode, type: 'GS1_GTIN', isGs1: true };
    } else {
      // Failed Modulo-10 checksum - optical glitch or misread!
      return { isValid: false, cleanCode, type: 'INVALID', errorReason: 'GS1_CHECKSUM_FAILED', isGs1: false };
    }
  }

  // QR code, URL, or JSON payload
  if (cleanCode.startsWith('http://') || cleanCode.startsWith('https://') || cleanCode.startsWith('{') || cleanCode.includes('://')) {
    return { isValid: true, cleanCode, type: 'QR_OR_URL', isGs1: false };
  }

  // Alphanumeric SKU, Warehouse Bin, or internal barcode (e.g. BIN-A-01, SKU-1049, ORD-59123)
  if (len >= 4 && len <= 64) {
    const isAlphanumeric = /^[A-Za-z0-9\-_./:#]+$/.test(cleanCode);
    if (isAlphanumeric) {
      return { 
        isValid: true, 
        cleanCode, 
        type: isPureDigits ? 'INTERNAL_CODE' : 'ALPHANUMERIC_SKU', 
        isGs1: false 
      };
    }
  }

  return { isValid: false, cleanCode, type: 'INVALID', errorReason: 'UNSUPPORTED_FORMAT', isGs1: false };
}

/**
 * Temporal Multi-Frame Consensus Stabilizer
 * 
 * Manages frame debouncing, consecutive frame matching, and duplicate suppression.
 */
export class BarcodeStabilizer {
  constructor(options = {}) {
    this.minMatchesForNonGs1 = options.minMatchesForNonGs1 || 2;
    this.frameWindowMs = options.frameWindowMs || 700;
    this.duplicateCooldownMs = options.duplicateCooldownMs || 800;

    this.candidateCode = '';
    this.candidateCount = 0;
    this.candidateFirstTime = 0;

    this.lastDispatchedCode = '';
    this.lastDispatchedTime = 0;
  }

  /**
   * Feeds a raw scan event into the stabilizer.
   * 
   * @param {any} rawInput - Camera onBarcodeScanned event or raw string
   * @param {{ bypassCooldown?: boolean, recordDispatch?: boolean }} [options]
   * @returns {{ code: string, type: string, instant: boolean } | null} Returns stabilized barcode or null
   */
  feed(rawInput, options = {}) {
    const evaluation = validateBarcode(rawInput);
    if (!evaluation.isValid) {
      return null;
    }

    const { bypassCooldown = false, recordDispatch = true } = options;
    const cleanCode = evaluation.cleanCode;
    const now = Date.now();

    // Duplicate burst suppression: ignore identical barcode if scanned recently (unless bypassed in Trigger/Button mode)
    if (!bypassCooldown && cleanCode === this.lastDispatchedCode && (now - this.lastDispatchedTime) < this.duplicateCooldownMs) {
      return null;
    }

    // 1. GS1 GTINs: Verified via Modulo-10 checksum.
    // False positive probability is mathematically negligible (< 0.001%), so accept on Frame 1.
    if (evaluation.isGs1) {
      if (recordDispatch) {
        this.lastDispatchedCode = cleanCode;
        this.lastDispatchedTime = now;
      }
      this.candidateCode = '';
      this.candidateCount = 0;
      return { code: cleanCode, type: evaluation.type, instant: true };
    }

    // 2. Non-GS1 codes (Warehouse bins, alphanumeric SKUs, QR codes):
    // Require N matching consecutive frames within time window to eliminate optical motion blur.
    if (this.candidateCode === cleanCode && (now - this.candidateFirstTime) <= this.frameWindowMs) {
      this.candidateCount += 1;
      if (this.candidateCount >= this.minMatchesForNonGs1) {
        if (recordDispatch) {
          this.lastDispatchedCode = cleanCode;
          this.lastDispatchedTime = now;
        }
        this.candidateCode = '';
        this.candidateCount = 0;
        return { code: cleanCode, type: evaluation.type, instant: false };
      }
    } else {
      // First frame for this non-GS1 candidate
      this.candidateCode = cleanCode;
      this.candidateCount = 1;
      this.candidateFirstTime = now;
    }

    return null;
  }

  /**
   * Explicitly records a dispatched barcode for cooldown tracking.
   */
  markDispatched(code) {
    if (!code) return;
    this.lastDispatchedCode = String(code).trim();
    this.lastDispatchedTime = Date.now();
  }

  /**
   * Resets internal candidate state (e.g. when camera closes or user navigates away).
   */
  reset() {
    this.candidateCode = '';
    this.candidateCount = 0;
    this.candidateFirstTime = 0;
  }

  /**
   * Clears the duplicate dispatch cooldown (e.g. for forced rescan).
   */
  clearCooldown() {
    this.lastDispatchedCode = '';
    this.lastDispatchedTime = 0;
  }
}
