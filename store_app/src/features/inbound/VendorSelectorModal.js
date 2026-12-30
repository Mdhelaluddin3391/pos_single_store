import React from 'react';
import { View, Text, TouchableOpacity, TextInput, ScrollView, Modal } from 'react-native';
import { X, Search, Handshake, Phone, Check, Building, Store, Truck } from 'lucide-react-native';

export function VendorSelectorModal({
  visible,
  onClose,
  vendorSearch,
  onVendorSearchChange,
  partnersList,
  distributorsList,
  wholesalersList,
  canHandleVendorPO,
  selectedVendorId,
  onSelectVendor,
}) {
  return (
    <Modal
      visible={visible}
      transparent={true}
      animationType="slide"
      onRequestClose={onClose}
    >
      <View style={{ flex: 1, backgroundColor: 'rgba(0,0,0,0.75)', justifyContent: 'flex-end' }}>
        <View style={{
          backgroundColor: '#18181B',
          borderTopLeftRadius: 24,
          borderTopRightRadius: 24,
          maxHeight: '85%',
          borderWidth: 1,
          borderColor: '#27272A',
          paddingBottom: 25,
        }}>
          <View style={{ alignItems: 'center', paddingTop: 12, paddingBottom: 6 }}>
            <View style={{ width: 40, height: 4, borderRadius: 2, backgroundColor: '#3F3F46' }} />
          </View>

          <View style={{
            flexDirection: 'row',
            justifyContent: 'space-between',
            alignItems: 'center',
            paddingHorizontal: 20,
            paddingBottom: 14,
            borderBottomWidth: 1,
            borderBottomColor: '#27272A',
          }}>
            <View>
              <Text style={{ color: '#fff', fontSize: 18, fontWeight: 'bold' }}>Select Sourcing / Supplier</Text>
              <Text style={{ color: '#71717A', fontSize: 12, marginTop: 2 }}>
                Choose procurement channel for this stock
              </Text>
            </View>
            <TouchableOpacity
              onPress={onClose}
              style={{ width: 36, height: 36, borderRadius: 18, backgroundColor: '#27272A', justifyContent: 'center', alignItems: 'center' }}
            >
              <X size={20} color="#A1A1AA" />
            </TouchableOpacity>
          </View>

          <View style={{ paddingHorizontal: 20, paddingTop: 14, paddingBottom: 10 }}>
            <View style={{
              flexDirection: 'row',
              alignItems: 'center',
              backgroundColor: '#27272A',
              borderRadius: 10,
              paddingHorizontal: 12,
              height: 42,
            }}>
              <Search size={18} color="#71717A" style={{ marginRight: 8 }} />
              <TextInput
                style={{ flex: 1, color: '#fff', fontSize: 14 }}
                placeholder="Search partner or distributor name / phone..."
                placeholderTextColor="#71717A"
                value={vendorSearch}
                onChangeText={onVendorSearchChange}
                clearButtonMode="while-editing"
              />
              {vendorSearch.length > 0 && (
                <TouchableOpacity onPress={() => onVendorSearchChange('')}>
                  <X size={16} color="#A1A1AA" />
                </TouchableOpacity>
              )}
            </View>
          </View>

          <ScrollView contentContainerStyle={{ paddingHorizontal: 20, paddingBottom: 20 }} keyboardShouldPersistTaps="handled">
            <View style={{ marginBottom: 20 }}>
              <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, marginBottom: 8 }}>
                <Handshake size={14} color="#FACC15" />
                <Text style={{ color: '#FACC15', fontSize: 11, fontWeight: 'bold', textTransform: 'uppercase', letterSpacing: 0.8 }}>
                  Partners (Consignment / Commission Based)
                </Text>
                <View style={{ backgroundColor: '#27272A', paddingHorizontal: 6, paddingVertical: 1, borderRadius: 10 }}>
                  <Text style={{ color: '#A1A1AA', fontSize: 10, fontWeight: 'bold' }}>{partnersList.length}</Text>
                </View>
              </View>

              {partnersList.length === 0 ? (
                <View style={{ backgroundColor: '#202023', borderRadius: 10, padding: 12, alignItems: 'center', borderWidth: 1, borderColor: '#27272A' }}>
                  <Text style={{ color: '#71717A', fontSize: 12 }}>
                    {vendorSearch.trim() ? 'No partners found matching search.' : 'No consignment partners registered.'}
                  </Text>
                </View>
              ) : (
                <View style={{ gap: 8 }}>
                  {partnersList.map((v) => {
                    const isSelected = selectedVendorId === v.id;
                    return (
                      <TouchableOpacity
                        key={v.id}
                        activeOpacity={0.7}
                        onPress={() => {
                          onSelectVendor(v.id);
                          onClose();
                        }}
                        style={{
                          backgroundColor: isSelected ? 'rgba(234, 179, 8, 0.1)' : '#202023',
                          borderWidth: 1,
                          borderColor: isSelected ? '#FACC15' : '#27272A',
                          borderRadius: 14,
                          padding: 14,
                          flexDirection: 'row',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                        }}
                      >
                        <View style={{ flexDirection: 'row', alignItems: 'center', flex: 1 }}>
                          <View style={{
                            width: 40,
                            height: 40,
                            borderRadius: 10,
                            backgroundColor: isSelected ? 'rgba(234, 179, 8, 0.2)' : '#27272A',
                            justifyContent: 'center',
                            alignItems: 'center',
                            marginRight: 12,
                          }}>
                            <Handshake size={20} color={isSelected ? '#FACC15' : '#A1A1AA'} />
                          </View>
                          <View style={{ flex: 1 }}>
                            <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                              <Text style={{ color: '#fff', fontSize: 14, fontWeight: 'bold' }}>{v.name}</Text>
                              <View style={{ backgroundColor: 'rgba(234, 179, 8, 0.15)', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 4 }}>
                                <Text style={{ color: '#FACC15', fontSize: 9, fontWeight: 'bold' }}>
                                  {parseFloat(v.default_commission_percentage || 0)}% COMM
                                </Text>
                              </View>
                            </View>
                            <View style={{ flexDirection: 'row', alignItems: 'center', gap: 4, marginTop: 3 }}>
                              <Phone size={11} color="#71717A" />
                              <Text style={{ color: '#71717A', fontSize: 11 }}>
                                {v.phone} • Consignment Settlement Payout on Sales
                              </Text>
                            </View>
                          </View>
                        </View>
                        {isSelected && (
                          <View style={{ width: 24, height: 24, borderRadius: 12, backgroundColor: '#FACC15', justifyContent: 'center', alignItems: 'center', marginLeft: 8 }}>
                            <Check size={16} color="#000" />
                          </View>
                        )}
                      </TouchableOpacity>
                    );
                  })}
                </View>
              )}
            </View>

            {canHandleVendorPO && (
              <View style={{ marginBottom: 20 }}>
                <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, marginBottom: 8 }}>
                  <Building size={14} color="#60A5FA" />
                  <Text style={{ color: '#60A5FA', fontSize: 11, fontWeight: 'bold', textTransform: 'uppercase', letterSpacing: 0.8 }}>
                    Distributors (Company Brand Invoices)
                  </Text>
                  <View style={{ backgroundColor: '#27272A', paddingHorizontal: 6, paddingVertical: 1, borderRadius: 10 }}>
                    <Text style={{ color: '#A1A1AA', fontSize: 10, fontWeight: 'bold' }}>{distributorsList.length}</Text>
                  </View>
                </View>

                {distributorsList.length === 0 ? (
                  <View style={{ backgroundColor: '#202023', borderRadius: 10, padding: 12, alignItems: 'center', borderWidth: 1, borderColor: '#27272A' }}>
                    <Text style={{ color: '#71717A', fontSize: 12 }}>
                      {vendorSearch.trim() ? 'No distributors found matching search.' : 'No company distributors registered yet.'}
                    </Text>
                  </View>
                ) : (
                  <View style={{ gap: 8 }}>
                    {distributorsList.map((v) => {
                      const isSelected = selectedVendorId === v.id;
                      return (
                        <TouchableOpacity
                          key={v.id}
                          activeOpacity={0.7}
                          onPress={() => {
                            onSelectVendor(v.id);
                            onClose();
                          }}
                          style={{
                            backgroundColor: isSelected ? 'rgba(59, 130, 246, 0.1)' : '#202023',
                            borderWidth: 1,
                            borderColor: isSelected ? '#60A5FA' : '#27272A',
                            borderRadius: 14,
                            padding: 14,
                            flexDirection: 'row',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                          }}
                        >
                          <View style={{ flexDirection: 'row', alignItems: 'center', flex: 1 }}>
                            <View style={{
                              width: 40,
                              height: 40,
                              borderRadius: 10,
                              backgroundColor: isSelected ? 'rgba(59, 130, 246, 0.2)' : '#27272A',
                              justifyContent: 'center',
                              alignItems: 'center',
                              marginRight: 12,
                            }}>
                              <Building size={20} color={isSelected ? '#60A5FA' : '#A1A1AA'} />
                            </View>
                            <View style={{ flex: 1 }}>
                              <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                                <Text style={{ color: '#fff', fontSize: 14, fontWeight: 'bold' }}>{v.name}</Text>
                                <View style={{ backgroundColor: 'rgba(59, 130, 246, 0.15)', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 4 }}>
                                  <Text style={{ color: '#60A5FA', fontSize: 9, fontWeight: 'bold' }}>
                                    {v.credit_period_days || 15}D CREDIT
                                  </Text>
                                </View>
                              </View>
                              <View style={{ flexDirection: 'row', alignItems: 'center', gap: 4, marginTop: 3 }}>
                                <Phone size={11} color="#71717A" />
                                <Text style={{ color: '#71717A', fontSize: 11 }}>
                                  {v.phone} • Net Payment on Credit Due Date
                                </Text>
                              </View>
                            </View>
                          </View>
                          {isSelected && (
                            <View style={{ width: 24, height: 24, borderRadius: 12, backgroundColor: '#60A5FA', justifyContent: 'center', alignItems: 'center', marginLeft: 8 }}>
                              <Check size={16} color="#000" />
                            </View>
                          )}
                        </TouchableOpacity>
                      );
                    })}
                  </View>
                )}
              </View>
            )}

            {(!vendorSearch.trim() || 'direct wholesale mandi self cash store open market'.includes(vendorSearch.trim().toLowerCase())) && (
              <View style={{ marginBottom: 20 }}>
                <Text style={{ color: '#71717A', fontSize: 11, fontWeight: 'bold', textTransform: 'uppercase', letterSpacing: 0.8, marginBottom: 8 }}>
                  Direct Store Sourcing (Open Market)
                </Text>
                <TouchableOpacity
                  activeOpacity={0.7}
                  onPress={() => {
                    onSelectVendor(null);
                    onClose();
                  }}
                  style={{
                    backgroundColor: selectedVendorId === null ? 'rgba(0, 230, 118, 0.1)' : '#202023',
                    borderWidth: 1,
                    borderColor: selectedVendorId === null ? '#00E676' : '#27272A',
                    borderRadius: 14,
                    padding: 14,
                    flexDirection: 'row',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                  }}
                >
                  <View style={{ flexDirection: 'row', alignItems: 'center', flex: 1 }}>
                    <View style={{
                      width: 40,
                      height: 40,
                      borderRadius: 10,
                      backgroundColor: selectedVendorId === null ? 'rgba(0, 230, 118, 0.2)' : '#27272A',
                      justifyContent: 'center',
                      alignItems: 'center',
                      marginRight: 12,
                    }}>
                      <Store size={22} color={selectedVendorId === null ? '#00E676' : '#A1A1AA'} />
                    </View>
                    <View style={{ flex: 1 }}>
                      <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                        <Text style={{ color: '#fff', fontSize: 14, fontWeight: 'bold' }}>
                          Direct Wholesale / Mandi Purchase
                        </Text>
                        <View style={{ backgroundColor: 'rgba(0, 230, 118, 0.15)', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 4 }}>
                          <Text style={{ color: '#00E676', fontSize: 9, fontWeight: 'bold' }}>100% MARGIN</Text>
                        </View>
                      </View>
                      <Text style={{ color: '#71717A', fontSize: 11, marginTop: 2 }}>
                        Open Mandi / Cash Purchase • Owned by ExiDash, No Supplier Ledger
                      </Text>
                    </View>
                  </View>
                  {selectedVendorId === null && (
                    <View style={{ width: 24, height: 24, borderRadius: 12, backgroundColor: '#00E676', justifyContent: 'center', alignItems: 'center', marginLeft: 8 }}>
                      <Check size={16} color="#000" />
                    </View>
                  )}
                </TouchableOpacity>
              </View>
            )}

            {wholesalersList.length > 0 && (
              <View style={{ marginBottom: 20 }}>
                <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, marginBottom: 8 }}>
                  <Truck size={14} color="#34D399" />
                  <Text style={{ color: '#34D399', fontSize: 11, fontWeight: 'bold', textTransform: 'uppercase', letterSpacing: 0.8 }}>
                    Wholesale Stockists / Mandi Traders
                  </Text>
                  <View style={{ backgroundColor: '#27272A', paddingHorizontal: 6, paddingVertical: 1, borderRadius: 10 }}>
                    <Text style={{ color: '#A1A1AA', fontSize: 10, fontWeight: 'bold' }}>{wholesalersList.length}</Text>
                  </View>
                </View>
                <View style={{ gap: 8 }}>
                  {wholesalersList.map((v) => {
                    const isSelected = selectedVendorId === v.id;
                    return (
                      <TouchableOpacity
                        key={v.id}
                        activeOpacity={0.7}
                        onPress={() => {
                          onSelectVendor(v.id);
                          onClose();
                        }}
                        style={{
                          backgroundColor: isSelected ? 'rgba(52, 211, 153, 0.1)' : '#202023',
                          borderWidth: 1,
                          borderColor: isSelected ? '#34D399' : '#27272A',
                          borderRadius: 14,
                          padding: 14,
                          flexDirection: 'row',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                        }}
                      >
                        <View style={{ flexDirection: 'row', alignItems: 'center', flex: 1 }}>
                          <View style={{
                            width: 40,
                            height: 40,
                            borderRadius: 10,
                            backgroundColor: isSelected ? 'rgba(52, 211, 153, 0.2)' : '#27272A',
                            justifyContent: 'center',
                            alignItems: 'center',
                            marginRight: 12,
                          }}>
                            <Truck size={20} color={isSelected ? '#34D399' : '#A1A1AA'} />
                          </View>
                          <View style={{ flex: 1 }}>
                            <Text style={{ color: '#fff', fontSize: 14, fontWeight: 'bold' }}>{v.name}</Text>
                            <View style={{ flexDirection: 'row', alignItems: 'center', gap: 4, marginTop: 3 }}>
                              <Phone size={11} color="#71717A" />
                              <Text style={{ color: '#71717A', fontSize: 11 }}>
                                {v.phone} • 100% Store Owned Stock
                              </Text>
                            </View>
                          </View>
                        </View>
                        {isSelected && (
                          <View style={{ width: 24, height: 24, borderRadius: 12, backgroundColor: '#34D399', justifyContent: 'center', alignItems: 'center', marginLeft: 8 }}>
                            <Check size={16} color="#000" />
                          </View>
                        )}
                      </TouchableOpacity>
                    );
                  })}
                </View>
              </View>
            )}
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}
