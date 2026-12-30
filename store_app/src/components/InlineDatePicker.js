import React, { useMemo } from 'react';
import { View, Text, TouchableOpacity, ScrollView, StyleSheet } from 'react-native';
import { Calendar as CalendarIcon, Clock, Check, RotateCcw } from 'lucide-react-native';

const MONTH_NAMES = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'
];

const FULL_MONTH_NAMES = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December'
];

// Helper to format Date to YYYY-MM-DD
export const formatDateToISO = (date) => {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
};

// Helper to format ISO date to readable string
export const formatReadableDate = (isoString) => {
  if (!isoString) return '';
  try {
    const parts = isoString.split('-');
    if (parts.length !== 3) return isoString;
    const year = parseInt(parts[0], 10);
    const month = parseInt(parts[1], 10) - 1;
    const day = parseInt(parts[2], 10);
    const d = new Date(year, month, day);
    return `${d.getDate()} ${MONTH_NAMES[d.getMonth()]} ${d.getFullYear()}`;
  } catch (e) {
    return isoString;
  }
};

// Helper to format Date to Indian format DD-MM-YYYY
export const formatDateToIndian = (isoString) => {
  if (!isoString) return '';
  try {
    const parts = String(isoString).split('-');
    if (parts.length !== 3) return String(isoString);
    const [year, month, day] = parts;
    return `${day}-${month}-${year}`;
  } catch (e) {
    return String(isoString);
  }
};

export default function InlineDatePicker({
  selectedDate,
  onSelectDate,
  isMfgMode = false,
  title,
  minDate,
  maxDate,
  allowClear = true,
  onClear,
}) {
  const today = useMemo(() => {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    return d;
  }, []);

  const todayISO = useMemo(() => formatDateToISO(today), [today]);
  const currentYear = today.getFullYear();
  const currentMonth = today.getMonth(); // 0-11
  const currentDay = today.getDate();

  // Parse current selectedDate or fallback
  const parsed = useMemo(() => {
    if (selectedDate && /^\d{4}-\d{2}-\d{2}$/.test(selectedDate)) {
      const parts = selectedDate.split('-');
      const y = parseInt(parts[0], 10);
      const m = parseInt(parts[1], 10) - 1;
      const d = parseInt(parts[2], 10);
      return { year: y, month: m, day: d, valid: true };
    }
    return {
      year: currentYear,
      month: currentMonth,
      day: currentDay,
      valid: false,
    };
  }, [selectedDate, currentYear, currentMonth, currentDay]);

  const activeYear = parsed.year;
  const activeMonth = parsed.month;
  const activeDay = parsed.day;

  // Year options
  const yearOptions = useMemo(() => {
    if (isMfgMode) {
      return [
        currentYear - 3,
        currentYear - 2,
        currentYear - 1,
        currentYear,
      ];
    }
    return [
      currentYear,
      currentYear + 1,
      currentYear + 2,
      currentYear + 3,
      currentYear + 4,
      currentYear + 5,
    ];
  }, [isMfgMode, currentYear]);

  // Max days in the selected month & year
  const daysInSelectedMonth = useMemo(() => {
    return new Date(activeYear, activeMonth + 1, 0).getDate();
  }, [activeYear, activeMonth]);

  // Quick preset buttons
  const presets = useMemo(() => {
    if (isMfgMode) {
      return [
        { label: 'Today', days: 0 },
        { label: '-7 Days', days: -7 },
        { label: '-15 Days', days: -15 },
        { label: '-1 Mo', days: -30 },
        { label: '-2 Mo', days: -60 },
        { label: '-3 Mo', days: -90 },
        { label: '-6 Mo', days: -180 },
      ];
    }
    return [
      { label: '+7 Days', days: 7 },
      { label: '+15 Days', days: 15 },
      { label: '+1 Mo', days: 30 },
      { label: '+3 Mo', days: 90 },
      { label: '+6 Mo', days: 180 },
      { label: '+9 Mo', days: 270 },
      { label: '+1 Yr', days: 365 },
      { label: '+2 Yr', days: 730 },
    ];
  }, [isMfgMode]);

  // Apply a combined date change
  const applyDate = (year, month, day) => {
    const maxDay = new Date(year, month + 1, 0).getDate();
    const clampedDay = Math.min(Math.max(1, day), maxDay);
    const dateStr = `${year}-${String(month + 1).padStart(2, '0')}-${String(clampedDay).padStart(2, '0')}`;
    onSelectDate(dateStr);
  };

  const handleSelectYear = (y) => {
    applyDate(y, activeMonth, activeDay);
  };

  const handleSelectMonth = (m) => {
    applyDate(activeYear, m, activeDay);
  };

  const handleSelectDay = (d) => {
    applyDate(activeYear, activeMonth, d);
  };

  const handleSelectEndOfMonth = () => {
    applyDate(activeYear, activeMonth, daysInSelectedMonth);
  };

  const handleSelectFirstOfMonth = () => {
    applyDate(activeYear, activeMonth, 1);
  };

  const handleApplyPreset = (daysOffset) => {
    const target = new Date(today);
    target.setDate(target.getDate() + daysOffset);
    onSelectDate(formatDateToISO(target));
  };

  // Human-readable difference description
  const timeDifferenceText = useMemo(() => {
    if (!selectedDate || !parsed.valid) return null;
    const sel = new Date(activeYear, activeMonth, activeDay);
    const diffMs = sel.getTime() - today.getTime();
    const diffDays = Math.round(diffMs / (1000 * 60 * 60 * 24));

    if (isMfgMode) {
      if (diffDays === 0) return 'Manufactured Today';
      if (diffDays < 0) {
        const absDays = Math.abs(diffDays);
        if (absDays < 30) return `Manufactured ${absDays} days ago`;
        const months = Math.round(absDays / 30);
        return `Manufactured ~${months} month${months > 1 ? 's' : ''} ago`;
      }
      return 'Future Date (Verify MFD)';
    } else {
      if (diffDays === 0) return 'Expires Today';
      if (diffDays > 0) {
        if (diffDays < 30) return `Expires in ${diffDays} days`;
        const months = Math.round(diffDays / 30);
        return `Expires in ~${months} month${months > 1 ? 's' : ''} (${diffDays} days left)`;
      }
      return `Already Expired (${Math.abs(diffDays)} days ago)`;
    }
  }, [selectedDate, parsed.valid, activeYear, activeMonth, activeDay, today, isMfgMode]);

  const isInvalidDate = useMemo(() => {
    if (!selectedDate) return false;
    if (!isMfgMode && selectedDate < todayISO) return true;
    if (isMfgMode && selectedDate > todayISO) return true;
    return false;
  }, [selectedDate, isMfgMode, todayISO]);

  return (
    <View style={styles.container}>
      {/* 1. Header & Live Date Summary */}
      <View style={styles.headerRow}>
        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8, flex: 1 }}>
          <CalendarIcon size={18} color="#00E676" />
          <View>
            <Text style={styles.titleText}>
              {title || (isMfgMode ? 'Manufacturing Date (MFD)' : 'Expiry Date')}
            </Text>
            <Text style={styles.subtitleText}>
              {isMfgMode ? 'Past/Pkd Date (Day - Month - Year)' : 'Direct Scroll Picker (Day - Month - Year)'}
            </Text>
          </View>
        </View>

        {selectedDate && allowClear ? (
          <TouchableOpacity
            onPress={() => (onClear ? onClear() : onSelectDate(''))}
            style={styles.clearBtn}
          >
            <RotateCcw size={13} color="#EF4444" style={{ marginRight: 4 }} />
            <Text style={styles.clearBtnText}>Clear</Text>
          </TouchableOpacity>
        ) : null}
      </View>

      {/* 2. Live Selected Date Banner */}
      <View style={[
        styles.selectedBanner,
        selectedDate && !isInvalidDate && styles.selectedBannerActive,
        isInvalidDate && styles.selectedBannerInvalid
      ]}>
        <View style={{ flex: 1 }}>
          <Text style={styles.selectedBannerLabel}>
            {isMfgMode ? 'SELECTED MFD / PKD' : 'SELECTED EXPIRY DATE'}
          </Text>
          <Text style={[
            styles.selectedBannerValue,
            !selectedDate && { color: '#777', fontSize: 14 }
          ]}>
            {selectedDate
              ? `${formatReadableDate(selectedDate)} (${formatDateToIndian(selectedDate)})`
              : 'Select date using Day / Month / Year pills below'}
          </Text>
          {timeDifferenceText ? (
            <Text style={[
              styles.timeDifferenceText,
              isInvalidDate && { color: '#F87171' }
            ]}>
              {timeDifferenceText}
            </Text>
          ) : null}
        </View>
        {selectedDate && !isInvalidDate && (
          <View style={styles.checkCircle}>
            <Check size={16} color="#000" />
          </View>
        )}
      </View>

      {/* 3. Quick Preset Chips */}
      <View style={styles.presetsSection}>
        <View style={{ flexDirection: 'row', alignItems: 'center', marginBottom: 6, gap: 5 }}>
          <Clock size={12} color="#00E676" />
          <Text style={styles.sectionLabel}>Quick Presets:</Text>
        </View>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.chipsScroll}>
          {presets.map((p) => (
            <TouchableOpacity
              key={p.label}
              onPress={() => handleApplyPreset(p.days)}
              style={styles.presetChip}
              activeOpacity={0.7}
            >
              <Text style={styles.presetChipText}>{p.label}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
      </View>

      {/* 4. Row 1: DAY SELECTOR (1 to 28/30/31 + Fast Shortcuts) */}
      <View style={styles.pickerRowSection}>
        <View style={styles.rowLabelContainer}>
          <Text style={styles.pickerRowLabel}>1. DAY / DATE</Text>
          <Text style={styles.pickerRowValue}>
            {parsed.valid ? `Day ${String(activeDay).padStart(2, '0')}` : 'Not Set'}
          </Text>
        </View>

        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.chipsScroll}>
          {/* Quick End of Month button - very common for FMCG */}
          <TouchableOpacity
            onPress={handleSelectEndOfMonth}
            style={[
              styles.pill,
              styles.specialDayPill,
              parsed.valid && activeDay === daysInSelectedMonth && styles.pillActive
            ]}
            activeOpacity={0.7}
          >
            <Text style={[
              styles.pillText,
              styles.specialDayPillText,
              parsed.valid && activeDay === daysInSelectedMonth && styles.pillTextActive
            ]}>
              End ({daysInSelectedMonth})
            </Text>
          </TouchableOpacity>

          {/* Quick 1st of Month button */}
          <TouchableOpacity
            onPress={handleSelectFirstOfMonth}
            style={[
              styles.pill,
              styles.specialDayPill,
              parsed.valid && activeDay === 1 && styles.pillActive
            ]}
            activeOpacity={0.7}
          >
            <Text style={[
              styles.pillText,
              styles.specialDayPillText,
              parsed.valid && activeDay === 1 && styles.pillTextActive
            ]}>
              1st
            </Text>
          </TouchableOpacity>

          {/* Days 1 to daysInSelectedMonth */}
          {Array.from({ length: daysInSelectedMonth }, (_, i) => i + 1).map((dNum) => {
            const isSelected = parsed.valid && activeDay === dNum;
            return (
              <TouchableOpacity
                key={dNum}
                onPress={() => handleSelectDay(dNum)}
                style={[
                  styles.pill,
                  styles.dayPill,
                  isSelected && styles.pillActive
                ]}
                activeOpacity={0.7}
              >
                <Text style={[
                  styles.pillText,
                  styles.dayPillText,
                  isSelected && styles.pillTextActive
                ]}>
                  {String(dNum).padStart(2, '0')}
                </Text>
              </TouchableOpacity>
            );
          })}
        </ScrollView>
      </View>

      {/* 5. Row 2: MONTH SELECTOR (12 Months) */}
      <View style={styles.pickerRowSection}>
        <View style={styles.rowLabelContainer}>
          <Text style={styles.pickerRowLabel}>2. MONTH</Text>
          <Text style={styles.pickerRowValue}>{FULL_MONTH_NAMES[activeMonth]}</Text>
        </View>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.chipsScroll}>
          {MONTH_NAMES.map((mName, mIdx) => {
            const isSelected = parsed.valid && activeMonth === mIdx;
            return (
              <TouchableOpacity
                key={mName}
                onPress={() => handleSelectMonth(mIdx)}
                style={[
                  styles.pill,
                  styles.monthPill,
                  isSelected && styles.pillActive
                ]}
                activeOpacity={0.7}
              >
                <Text style={[
                  styles.pillText,
                  isSelected && styles.pillTextActive
                ]}>
                  {mName}
                </Text>
              </TouchableOpacity>
            );
          })}
        </ScrollView>
      </View>

      {/* 6. Row 3: YEAR SELECTOR */}
      <View style={styles.pickerRowSection}>
        <View style={styles.rowLabelContainer}>
          <Text style={styles.pickerRowLabel}>3. YEAR</Text>
          <Text style={styles.pickerRowValue}>{activeYear}</Text>
        </View>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.chipsScroll}>
          {yearOptions.map((y) => {
            const isSelected = parsed.valid && activeYear === y;
            return (
              <TouchableOpacity
                key={y}
                onPress={() => handleSelectYear(y)}
                style={[
                  styles.pill,
                  styles.yearPill,
                  isSelected && styles.pillActive
                ]}
                activeOpacity={0.7}
              >
                <Text style={[
                  styles.pillText,
                  styles.yearPillText,
                  isSelected && styles.pillTextActive
                ]}>
                  {y}
                </Text>
              </TouchableOpacity>
            );
          })}
        </ScrollView>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    backgroundColor: '#1E1E1E',
    borderRadius: 12,
    padding: 14,
    borderWidth: 1,
    borderColor: '#333',
    marginVertical: 4,
  },
  headerRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 10,
  },
  titleText: {
    color: '#FFFFFF',
    fontSize: 14,
    fontWeight: '700',
  },
  subtitleText: {
    color: '#888888',
    fontSize: 11,
    marginTop: 1,
  },
  clearBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 8,
    paddingVertical: 3,
    backgroundColor: '#2A1A1A',
    borderRadius: 6,
    borderWidth: 1,
    borderColor: '#EF444450',
  },
  clearBtnText: {
    color: '#EF4444',
    fontSize: 11,
    fontWeight: '700',
  },
  selectedBanner: {
    backgroundColor: '#252525',
    borderRadius: 10,
    padding: 12,
    borderWidth: 1,
    borderColor: '#3D3D3D',
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 12,
  },
  selectedBannerActive: {
    backgroundColor: '#00E67612',
    borderColor: '#00E676',
  },
  selectedBannerInvalid: {
    backgroundColor: '#EF444415',
    borderColor: '#EF4444',
  },
  selectedBannerLabel: {
    color: '#888888',
    fontSize: 10,
    fontWeight: '700',
    letterSpacing: 0.5,
    textTransform: 'uppercase',
  },
  selectedBannerValue: {
    color: '#FFFFFF',
    fontSize: 15,
    fontWeight: '800',
    marginTop: 2,
  },
  timeDifferenceText: {
    color: '#00E676',
    fontSize: 12,
    fontWeight: '600',
    marginTop: 3,
  },
  checkCircle: {
    width: 28,
    height: 28,
    borderRadius: 14,
    backgroundColor: '#00E676',
    justifyContent: 'center',
    alignItems: 'center',
    marginLeft: 8,
  },
  presetsSection: {
    marginBottom: 12,
  },
  sectionLabel: {
    color: '#00E676',
    fontSize: 11,
    fontWeight: '700',
    textTransform: 'uppercase',
    letterSpacing: 0.5,
  },
  chipsScroll: {
    flexDirection: 'row',
    gap: 6,
    paddingVertical: 2,
  },
  presetChip: {
    backgroundColor: '#262626',
    borderWidth: 1,
    borderColor: '#404040',
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 8,
  },
  presetChipText: {
    color: '#00E676',
    fontSize: 11,
    fontWeight: '700',
  },
  pickerRowSection: {
    marginBottom: 10,
  },
  rowLabelContainer: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 5,
  },
  pickerRowLabel: {
    color: '#9E9E9E',
    fontSize: 11,
    fontWeight: '700',
    letterSpacing: 0.5,
  },
  pickerRowValue: {
    color: '#00E676',
    fontSize: 12,
    fontWeight: '700',
  },
  pill: {
    backgroundColor: '#272727',
    borderWidth: 1,
    borderColor: '#3E3E3E',
    paddingVertical: 8,
    borderRadius: 8,
    alignItems: 'center',
    justifyContent: 'center',
  },
  pillActive: {
    backgroundColor: '#00E676',
    borderColor: '#00E676',
  },
  pillText: {
    color: '#CCCCCC',
    fontSize: 13,
    fontWeight: '600',
  },
  pillTextActive: {
    color: '#000000',
    fontWeight: '800',
  },
  yearPill: {
    paddingHorizontal: 16,
    minWidth: 70,
  },
  yearPillText: {
    fontSize: 14,
  },
  monthPill: {
    paddingHorizontal: 14,
    minWidth: 52,
  },
  dayPill: {
    paddingHorizontal: 11,
    minWidth: 42,
  },
  dayPillText: {
    fontSize: 13,
  },
  specialDayPill: {
    paddingHorizontal: 12,
    borderColor: '#00E67650',
    backgroundColor: '#1E2D24',
  },
  specialDayPillText: {
    color: '#00E676',
    fontWeight: '700',
    fontSize: 12,
  },
});
