import React, { useEffect, useMemo, useState } from 'react';
import {
  Modal,
  View,
  Text,
  TouchableOpacity,
  TextInput,
  ScrollView,
  ActivityIndicator,
  StyleSheet,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { X, Search, Plus, Check, Tag, Layers, Lock, AlertCircle } from 'lucide-react-native';

/**
 * Searchable bottom/full modal picker for Categories (L1 / L2 / L3 hierarchy with
 * live child inspection & duplicate detection), Brands, and Vendors.
 * Strictly RBAC-gated via `canCreate`.
 */
export default function SearchableTaxonomyPickerModal({
  visible,
  mode = 'category', // 'category' | 'brand' | 'vendor'
  items = [],
  selectedId = '',
  allowNone = true,
  noneLabel = 'No Brand',
  canCreate = false,
  restrictedHint = 'Only Supervisors, Inventory Managers, or Admins can create new entries.',
  onSelect,
  onCreateNew, // async (name, extra) => createdItem
  onClose,
}) {
  const [query, setQuery] = useState('');
  const [showCreateBox, setShowCreateBox] = useState(false);
  const [newName, setNewName] = useState('');
  const [newParentId, setNewParentId] = useState('');
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState('');
  const [expandedParentId, setExpandedParentId] = useState('');

  useEffect(() => {
    setQuery('');
    setShowCreateBox(false);
    setNewName('');
    setNewParentId('');
    setCreateError('');
    setExpandedParentId('');
  }, [visible, mode]);

  const isBrand = mode === 'brand';
  const isVendor = mode === 'vendor';
  const allowCreate = Boolean(canCreate && onCreateNew && !isVendor);

  // Only L1 & L2 can be parents (system enforces max 3 levels: L1 > L2 > L3)
  const parentCategories = useMemo(() => {
    if (isBrand || isVendor) return [];
    return (items || []).filter((c) => c.level === 'L1' || c.level === 'L2' || !c.parent);
  }, [items, isBrand, isVendor]);

  // Existing direct children of currently selected parent inside "+ New Category"
  const selectedParentObj = useMemo(
    () => (newParentId ? (items || []).find((c) => String(c.id) === String(newParentId)) : null),
    [items, newParentId]
  );

  const computedLevel = useMemo(() => {
    if (!selectedParentObj) return 'L1';
    return selectedParentObj.level === 'L2' ? 'L3' : 'L2';
  }, [selectedParentObj]);

  const existingChildrenOfParent = useMemo(() => {
    if (isBrand || isVendor) return [];
    if (!newParentId) return (items || []).filter((c) => !c.parent);
    return (items || []).filter((c) => String(c.parent) === String(newParentId));
  }, [items, newParentId, isBrand, isVendor]);

  // Live duplicate / similar check as user types new name
  const duplicateMatches = useMemo(() => {
    const clean = newName.trim().toLowerCase();
    if (clean.length < 2 || isVendor) return [];
    const pool = isBrand ? (items || []) : existingChildrenOfParent;
    return pool
      .filter((it) => String(it.name || '').toLowerCase().includes(clean))
      .slice(0, 4);
  }, [newName, isBrand, isVendor, items, existingChildrenOfParent]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = Array.isArray(items) ? items : [];
    if (!q) return list;
    return list.filter((it) => {
      const name = String(it.name || '').toLowerCase();
      const path = String(it.full_path || '').toLowerCase();
      return name.includes(q) || path.includes(q);
    });
  }, [items, query]);

  const handleCreate = async () => {
    const clean = newName.trim();
    if (!clean) {
      setCreateError(`Enter ${isBrand ? 'brand' : 'category'} name`);
      return;
    }
    if (!allowCreate || creating) return;
    setCreating(true);
    setCreateError('');
    try {
      const extra = isBrand
        ? {}
        : {
            level: computedLevel,
            parent: newParentId ? Number(newParentId) : null,
          };
      const created = await onCreateNew(clean, extra);
      if (created && created.id) {
        onSelect(String(created.id), created);
        setNewName('');
        setNewParentId('');
        setShowCreateBox(false);
        setQuery('');
        onClose();
      }
    } catch (err) {
      setCreateError(
        err?.response?.data?.error ||
          err?.response?.data?.detail ||
          err?.response?.data?.name?.[0] ||
          err?.message ||
          `Could not create ${isBrand ? 'brand' : 'category'}`
      );
    } finally {
      setCreating(false);
    }
  };

  return (
    <Modal visible={visible} animationType="slide" transparent={false} onRequestClose={onClose}>
      <SafeAreaView style={styles.container}>
        <View style={styles.header}>
          <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8, flex: 1 }}>
            {isBrand ? <Tag size={18} color="#4ADE80" /> : <Layers size={18} color="#4ADE80" />}
            <View>
              <Text style={styles.title}>
                {isVendor
                  ? `Select Vendor (${items.length})`
                  : isBrand
                    ? `Select Brand (${items.length})`
                    : `Select Category (${items.length})`}
              </Text>
              <Text style={styles.sub}>
                {isVendor
                  ? 'Supplier, distributor, or consignment partner'
                  : isBrand
                    ? allowCreate
                      ? 'Search existing brands or create a new brand'
                      : 'Search existing brands (view-only for your role)'
                    : allowCreate
                      ? 'Browse L1 / L2 / L3 tree, check children & add new'
                      : 'Browse L1 / L2 / L3 hierarchy (view-only for your role)'}
              </Text>
            </View>
          </View>
          <TouchableOpacity onPress={onClose} style={styles.closeBtn}>
            <X size={20} color="#E2E8F0" />
          </TouchableOpacity>
        </View>

        <View style={styles.searchRow}>
          <View style={styles.searchInputWrap}>
            <Search size={16} color="#94A3B8" style={{ marginRight: 8 }} />
            <TextInput
              style={styles.searchInput}
              value={query}
              onChangeText={setQuery}
              placeholder={
                isVendor
                  ? 'Search vendor name or phone...'
                  : isBrand
                    ? 'Search brands...'
                    : 'Search categories (e.g. Milk, Namkeen)...'
              }
              placeholderTextColor="#64748B"
              autoFocus={false}
            />
            {query.length > 0 && (
              <TouchableOpacity onPress={() => setQuery('')}>
                <X size={16} color="#94A3B8" />
              </TouchableOpacity>
            )}
          </View>

          {allowCreate && (
            <TouchableOpacity
              onPress={() => {
                setShowCreateBox((p) => !p);
                setCreateError('');
                if (!newName && query.trim()) setNewName(query.trim());
              }}
              style={[styles.createToggleBtn, showCreateBox && styles.createToggleBtnActive]}
            >
              <Plus size={15} color={showCreateBox ? '#000' : '#4ADE80'} />
              <Text style={[styles.createToggleText, showCreateBox && { color: '#000' }]}>
                {isBrand ? 'New Brand' : 'New Cat'}
              </Text>
            </TouchableOpacity>
          )}
        </View>

        {!isVendor && !allowCreate && (
          <View style={styles.readOnlyBar}>
            <Lock size={13} color="#F59E0B" />
            <Text style={styles.readOnlyText}>{restrictedHint}</Text>
          </View>
        )}

        {showCreateBox && allowCreate && (
          <View style={styles.createCard}>
            <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
              <Text style={styles.createTitle}>
                {isBrand ? 'Create New Brand' : `Create ${computedLevel} ${newParentId ? 'Child Category' : 'Root Category'}`}
              </Text>
              {!isBrand && (
                <View style={styles.levelBadge}>
                  <Text style={styles.levelBadgeText}>{computedLevel}</Text>
                </View>
              )}
            </View>

            {!isBrand && (
              <View style={{ marginBottom: 8 }}>
                <Text style={styles.createLabel}>1. Select Parent Category (optional — blank = L1 Root)</Text>
                <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginTop: 4 }}>
                  <View style={{ flexDirection: 'row', gap: 6 }}>
                    <TouchableOpacity
                      onPress={() => setNewParentId('')}
                      style={[styles.lvlPill, !newParentId && styles.lvlPillActive]}
                    >
                      <Text style={[styles.lvlPillText, !newParentId && styles.lvlPillTextActive]}>
                        None (L1 Root)
                      </Text>
                    </TouchableOpacity>
                    {parentCategories.map((pc) => {
                      const sel = String(newParentId) === String(pc.id);
                      return (
                        <TouchableOpacity
                          key={pc.id}
                          onPress={() => setNewParentId(String(pc.id))}
                          style={[styles.lvlPill, sel && styles.lvlPillActive]}
                        >
                          <Text style={[styles.lvlPillText, sel && styles.lvlPillTextActive]}>
                            [{pc.level || 'L1'}] {pc.name}
                          </Text>
                        </TouchableOpacity>
                      );
                    })}
                  </View>
                </ScrollView>

                {/* Live Existing Children Preview */}
                <View style={styles.childrenPreviewBox}>
                  <Text style={styles.childrenPreviewTitle}>
                    Existing {newParentId ? `children under "${selectedParentObj?.name}"` : 'root categories'} ({existingChildrenOfParent.length})
                  </Text>
                  {existingChildrenOfParent.length === 0 ? (
                    <Text style={styles.childrenPreviewEmpty}>No child categories yet — safe to create first one.</Text>
                  ) : (
                    <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginTop: 4 }}>
                      <View style={{ flexDirection: 'row', gap: 6 }}>
                        {existingChildrenOfParent.map((ch) => (
                          <TouchableOpacity
                            key={ch.id}
                            onPress={() => {
                              onSelect(String(ch.id), ch);
                              setShowCreateBox(false);
                              onClose();
                            }}
                            style={styles.childChip}
                          >
                            <Text style={styles.childChipText}>{ch.name}</Text>
                          </TouchableOpacity>
                        ))}
                      </View>
                    </ScrollView>
                  )}
                </View>
              </View>
            )}

            <Text style={styles.createLabel}>
              {isBrand ? 'Brand Name' : `2. ${computedLevel} Category Name`}
            </Text>
            <TextInput
              style={styles.createInput}
              value={newName}
              onChangeText={(t) => {
                setNewName(t);
                setCreateError('');
              }}
              placeholder={isBrand ? 'e.g. Amul, Britannia, Haldiram' : newParentId ? 'e.g. Organic Pulses' : 'e.g. Grocery & Staples'}
              placeholderTextColor="#64748B"
            />

            {duplicateMatches.length > 0 && (
              <View style={styles.dupBox}>
                <View style={{ flexDirection: 'row', alignItems: 'center', gap: 5, marginBottom: 4 }}>
                  <AlertCircle size={12} color="#F59E0B" />
                  <Text style={styles.dupTitle}>Already exists — tap to select instead:</Text>
                </View>
                <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 6 }}>
                  {duplicateMatches.map((m) => (
                    <TouchableOpacity
                      key={m.id}
                      onPress={() => {
                        onSelect(String(m.id), m);
                        setShowCreateBox(false);
                        onClose();
                      }}
                      style={styles.dupChip}
                    >
                      <Text style={styles.dupChipText}>{m.full_path || m.name}</Text>
                    </TouchableOpacity>
                  ))}
                </View>
              </View>
            )}

            {createError ? <Text style={styles.errText}>{createError}</Text> : null}

            <View style={{ flexDirection: 'row', gap: 8, marginTop: 10 }}>
              <TouchableOpacity
                onPress={() => setShowCreateBox(false)}
                style={styles.cancelCreateBtn}
              >
                <Text style={{ color: '#94A3B8', fontWeight: '600', fontSize: 12 }}>Cancel</Text>
              </TouchableOpacity>
              <TouchableOpacity
                onPress={handleCreate}
                disabled={creating}
                style={styles.submitCreateBtn}
              >
                {creating ? (
                  <ActivityIndicator size="small" color="#000" />
                ) : (
                  <Text style={{ color: '#000', fontWeight: 'bold', fontSize: 12 }}>
                    {isBrand ? 'Create & Select Brand' : `Create ${computedLevel} & Select`}
                  </Text>
                )}
              </TouchableOpacity>
            </View>
          </View>
        )}

        <ScrollView style={{ flex: 1 }} contentContainerStyle={{ padding: 14, paddingBottom: 40 }} keyboardShouldPersistTaps="handled">
          {allowNone && (
            <TouchableOpacity
              onPress={() => {
                onSelect('', null);
                onClose();
              }}
              style={[styles.rowItem, !selectedId && styles.rowItemActive]}
            >
              <Text style={[styles.rowTitle, !selectedId && { color: '#4ADE80' }]}>{noneLabel}</Text>
              {!selectedId && <Check size={16} color="#4ADE80" />}
            </TouchableOpacity>
          )}

          {filtered.length === 0 ? (
            <View style={{ alignItems: 'center', paddingVertical: 40 }}>
              <Text style={{ color: '#94A3B8', fontSize: 13 }}>
                No matching {isBrand ? 'brands' : isVendor ? 'vendors' : 'categories'} found.
              </Text>
            </View>
          ) : (
            filtered.map((it) => {
              const isSelected = String(selectedId) === String(it.id);
              const displayLabel = !isBrand && it.full_path ? it.full_path : it.name;
              const directChildren = !isBrand && !isVendor
                ? (items || []).filter((c) => String(c.parent) === String(it.id))
                : [];
              const isExpanded = expandedParentId === String(it.id);
              return (
                <View key={it.id} style={{ marginBottom: 6 }}>
                  <TouchableOpacity
                    onPress={() => {
                      onSelect(String(it.id), it);
                      onClose();
                    }}
                    style={[styles.rowItem, { marginBottom: 0 }, isSelected && styles.rowItemActive]}
                  >
                    <View style={{ flex: 1, marginRight: 8 }}>
                      <Text style={[styles.rowTitle, isSelected && { color: '#4ADE80' }]}>
                        {displayLabel}
                      </Text>
                      {!isBrand && !isVendor && (
                        <Text style={styles.rowSub}>
                          {it.level || 'L1'} • {it.products_count ?? 0} SKUs
                          {(it.pos_items_count ?? 0) > 0 ? ` • ${it.pos_items_count} POS` : ''}
                          {directChildren.length > 0 ? ` • ${directChildren.length} children` : ''}
                        </Text>
                      )}
                      {isBrand && (
                        <Text style={styles.rowSub}>
                          {it.products_count ?? 0} SKUs
                          {(it.pos_items_count ?? 0) > 0 ? ` • ${it.pos_items_count} POS` : ''}
                        </Text>
                      )}
                    </View>
                    <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
                      {directChildren.length > 0 && (
                        <TouchableOpacity
                          onPress={(e) => {
                            e.stopPropagation();
                            setExpandedParentId(isExpanded ? '' : String(it.id));
                          }}
                          style={styles.inspectBtn}
                        >
                          <Text style={styles.inspectBtnText}>
                            {isExpanded ? 'Hide' : `Children (${directChildren.length})`}
                          </Text>
                        </TouchableOpacity>
                      )}
                      {allowCreate && !isBrand && !isVendor && it.level !== 'L3' && (
                        <TouchableOpacity
                          onPress={(e) => {
                            e.stopPropagation();
                            setNewParentId(String(it.id));
                            setNewName('');
                            setCreateError('');
                            setShowCreateBox(true);
                          }}
                          style={styles.addChildBtn}
                        >
                          <Plus size={12} color="#4ADE80" />
                          <Text style={styles.addChildBtnText}>Child</Text>
                        </TouchableOpacity>
                      )}
                      {isSelected && <Check size={16} color="#4ADE80" />}
                    </View>
                  </TouchableOpacity>

                  {isExpanded && directChildren.length > 0 && (
                    <View style={styles.expandedChildrenWrap}>
                      {directChildren.map((ch) => (
                        <TouchableOpacity
                          key={ch.id}
                          onPress={() => {
                            onSelect(String(ch.id), ch);
                            onClose();
                          }}
                          style={styles.expandedChildRow}
                        >
                          <Text style={styles.expandedChildText}>↳ {ch.name}</Text>
                          <Text style={styles.rowSub}>{ch.level || 'L2'} • {ch.products_count ?? 0} SKUs</Text>
                        </TouchableOpacity>
                      ))}
                    </View>
                  )}
                </View>
              );
            })
          )}
        </ScrollView>
      </SafeAreaView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#0F172A' },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    padding: 14,
    borderBottomWidth: 1,
    borderBottomColor: '#262626',
    backgroundColor: '#181818',
  },
  title: { color: '#FFF', fontSize: 16, fontWeight: 'bold' },
  sub: { color: '#94A3B8', fontSize: 11, marginTop: 1 },
  closeBtn: {
    width: 34,
    height: 34,
    borderRadius: 17,
    backgroundColor: '#262626',
    alignItems: 'center',
    justifyContent: 'center',
  },
  searchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    padding: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#222',
  },
  searchInputWrap: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#1E293B',
    borderRadius: 10,
    borderWidth: 1,
    borderColor: '#333',
    paddingHorizontal: 10,
    height: 40,
  },
  searchInput: { flex: 1, color: '#FFF', fontSize: 13 },
  createToggleBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
    backgroundColor: '#4ADE8018',
    borderWidth: 1,
    borderColor: '#4ADE80',
    borderRadius: 10,
    paddingHorizontal: 10,
    height: 40,
  },
  createToggleBtnActive: {
    backgroundColor: '#4ADE80',
  },
  createToggleText: { color: '#4ADE80', fontSize: 12, fontWeight: '700' },
  readOnlyBar: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: 14,
    paddingVertical: 8,
    backgroundColor: '#F59E0B14',
    borderBottomWidth: 1,
    borderBottomColor: '#F59E0B33',
  },
  readOnlyText: { color: '#FCD34D', fontSize: 11, flex: 1 },
  createCard: {
    margin: 12,
    padding: 12,
    borderRadius: 12,
    backgroundColor: '#1C1C1E',
    borderWidth: 1,
    borderColor: '#333',
  },
  createTitle: { color: '#FFF', fontSize: 13, fontWeight: '700' },
  levelBadge: {
    backgroundColor: '#4ADE8022',
    borderWidth: 1,
    borderColor: '#4ADE8066',
    borderRadius: 6,
    paddingHorizontal: 6,
    paddingVertical: 2,
  },
  levelBadgeText: { color: '#4ADE80', fontSize: 10, fontWeight: '700' },
  createLabel: { color: '#94A3B8', fontSize: 11, marginBottom: 4 },
  createInput: {
    backgroundColor: '#0F172A',
    borderWidth: 1,
    borderColor: '#333',
    borderRadius: 8,
    paddingHorizontal: 10,
    height: 38,
    color: '#FFF',
    fontSize: 13,
  },
  lvlPill: {
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
    backgroundColor: '#262626',
    borderWidth: 1,
    borderColor: '#383838',
  },
  lvlPillActive: {
    backgroundColor: '#4ADE8022',
    borderColor: '#4ADE80',
  },
  lvlPillText: { color: '#CBD5E1', fontSize: 11, fontWeight: '600' },
  lvlPillTextActive: { color: '#4ADE80' },
  childrenPreviewBox: {
    marginTop: 8,
    padding: 8,
    borderRadius: 8,
    backgroundColor: '#141416',
    borderWidth: 1,
    borderColor: '#2A2A2E',
  },
  childrenPreviewTitle: { color: '#94A3B8', fontSize: 10, fontWeight: '600' },
  childrenPreviewEmpty: { color: '#64748B', fontSize: 11, marginTop: 2 },
  childChip: {
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 6,
    backgroundColor: '#27272A',
    borderWidth: 1,
    borderColor: '#3F3F46',
  },
  childChipText: { color: '#E2E8F0', fontSize: 11 },
  dupBox: {
    marginTop: 8,
    padding: 8,
    borderRadius: 8,
    backgroundColor: '#F59E0B14',
    borderWidth: 1,
    borderColor: '#F59E0B44',
  },
  dupTitle: { color: '#FCD34D', fontSize: 11, fontWeight: '600' },
  dupChip: {
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 6,
    backgroundColor: '#F59E0B22',
    borderWidth: 1,
    borderColor: '#F59E0B66',
  },
  dupChipText: { color: '#FEF3C7', fontSize: 11, fontWeight: '600' },
  errText: { color: '#F87171', fontSize: 11, marginTop: 6 },
  cancelCreateBtn: {
    flex: 1,
    height: 36,
    borderRadius: 8,
    backgroundColor: '#27272A',
    alignItems: 'center',
    justifyContent: 'center',
  },
  submitCreateBtn: {
    flex: 2,
    height: 36,
    borderRadius: 8,
    backgroundColor: '#4ADE80',
    alignItems: 'center',
    justifyContent: 'center',
  },
  rowItem: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    padding: 12,
    borderRadius: 10,
    backgroundColor: '#1A1A1D',
    borderWidth: 1,
    borderColor: '#26262A',
    marginBottom: 6,
  },
  rowItemActive: {
    borderColor: '#4ADE80',
    backgroundColor: '#4ADE8012',
  },
  rowTitle: { color: '#F1F5F9', fontSize: 13, fontWeight: '600' },
  rowSub: { color: '#94A3B8', fontSize: 11, marginTop: 2 },
  inspectBtn: {
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 6,
    backgroundColor: '#27272A',
    borderWidth: 1,
    borderColor: '#3F3F46',
  },
  inspectBtnText: { color: '#CBD5E1', fontSize: 10, fontWeight: '600' },
  addChildBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 2,
    paddingHorizontal: 7,
    paddingVertical: 4,
    borderRadius: 6,
    backgroundColor: '#4ADE8018',
    borderWidth: 1,
    borderColor: '#4ADE8066',
  },
  addChildBtnText: { color: '#4ADE80', fontSize: 10, fontWeight: '700' },
  expandedChildrenWrap: {
    marginLeft: 14,
    paddingLeft: 10,
    borderLeftWidth: 1,
    borderLeftColor: '#334155',
    marginTop: 4,
    gap: 4,
  },
  expandedChildRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingVertical: 7,
    paddingHorizontal: 10,
    borderRadius: 8,
    backgroundColor: '#161619',
    borderWidth: 1,
    borderColor: '#242428',
  },
  expandedChildText: { color: '#CBD5E1', fontSize: 12, fontWeight: '500' },
});
