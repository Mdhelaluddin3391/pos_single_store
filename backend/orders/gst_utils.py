from decimal import Decimal, ROUND_HALF_UP


def _dec(val, default='0.00'):
    try:
        if val is None or val == '':
            return Decimal(default)
        return Decimal(str(val))
    except Exception:
        return Decimal(default)


def _has_registered_gst(order) -> bool:
    """Return True only when the order's store has a registered GSTIN or explicit tax > 0."""
    store = getattr(order, 'store', None)
    gstin = str(getattr(store, 'gstin', '') or '').strip() if store else ''
    order_tax = _dec(getattr(order, 'tax', 0), '0.00')
    return bool(gstin) or order_tax > Decimal('0.00')


def compute_order_gst_breakdown(order, force: bool = False, subtract_returns: bool = False):
    """
    Computes HSN-wise and GST slab-wise CGST/SGST tax breakdown for an Order
    using Indian retail MRP-inclusive GST calculation (CGST Act Section 15(3)
    discount-prorated taxable value) without schema changes.
    Returns an empty disabled breakdown unless the store has a GSTIN or explicit tax > 0.
    """
    if not order or (not force and not _has_registered_gst(order)):
        return {
            'gst_enabled': False,
            'slabs': [],
            'total_taxable': 0.0,
            'total_cgst': 0.0,
            'total_sgst': 0.0,
            'total_gst': 0.0,
        }

    prefetched = getattr(order, '_prefetched_objects_cache', {})
    if prefetched and 'items' in prefetched:
        raw_items = [it for it in prefetched['items'] if not getattr(it, 'is_cancelled', False)]
    else:
        raw_items = list(
            order.items.filter(is_cancelled=False).select_related('product', 'product__parent_product', 'pos_item')
        )

    returned_qty_by_item = {}
    if subtract_returns:
        try:
            from orders.models import CustomerReturnExchange
            for ret in CustomerReturnExchange.objects.filter(order=order, action='RETURN').values('order_item_id', 'quantity'):
                oid = ret['order_item_id']
                returned_qty_by_item[oid] = returned_qty_by_item.get(oid, Decimal('0')) + _dec(ret['quantity'], '0')
        except Exception:
            pass

    is_offline = getattr(order, 'order_type', 'OFFLINE') == 'OFFLINE'

    # First pass: collect active lines & gross subtotal so order-level discount_amount is prorated cleanly
    line_entries = []
    gross_subtotal = Decimal('0.00')
    for item in raw_items:
        if getattr(item, 'is_free_gift', False):
            continue
        eff_qty = item.picked_quantity if item.picked_quantity is not None else item.quantity
        qty = _dec(item.quantity if is_offline else eff_qty, '1')
        if subtract_returns and item.id in returned_qty_by_item:
            qty = max(Decimal('0'), qty - returned_qty_by_item[item.id])
        if qty <= Decimal('0'):
            continue
        unit_price = _dec(item.price, '0.00')
        gross_line = (unit_price * qty).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if gross_line <= Decimal('0.00'):
            continue
        gross_subtotal += gross_line
        line_entries.append((item, gross_line))

    # Proportionally allocate order-level discount_amount across lines (CGST Sec 15(3))
    bill_discount = min(max(Decimal('0.00'), _dec(getattr(order, 'discount_amount', 0), '0.00')), gross_subtotal)
    net_target = (gross_subtotal - bill_discount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    net_lines = []
    if bill_discount > Decimal('0.00') and gross_subtotal > Decimal('0.00'):
        ratio = net_target / gross_subtotal
        running_net = Decimal('0.00')
        largest_idx = 0
        largest_val = Decimal('-1')
        for idx, (item, gross_line) in enumerate(line_entries):
            nl = (gross_line * ratio).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            net_lines.append([item, nl])
            running_net += nl
            if gross_line > largest_val:
                largest_val = gross_line
                largest_idx = idx
        diff = net_target - running_net
        if diff != Decimal('0.00') and net_lines:
            net_lines[largest_idx][1] = max(Decimal('0.00'), net_lines[largest_idx][1] + diff)
    else:
        net_lines = [[item, gross_line] for item, gross_line in line_entries]

    groups = {}

    for item, net_line in net_lines:
        if net_line <= Decimal('0.00'):
            continue

        prod = getattr(item, 'product', None)
        parent = getattr(prod, 'parent_product', None) if prod else None
        pos_it = getattr(item, 'pos_item', None)

        raw_gst = getattr(item, 'gst_rate', None)
        if raw_gst is None:
            if prod and getattr(prod, 'gst_rate', None) is not None:
                raw_gst = prod.gst_rate
            elif parent and getattr(parent, 'gst_rate', None) is not None:
                raw_gst = parent.gst_rate
            elif pos_it and getattr(pos_it, 'gst_rate', None) is not None:
                raw_gst = pos_it.gst_rate

        gst_rate = _dec(raw_gst, '0.00').quantize(Decimal('0.01'))

        hsn_code = (
            (getattr(item, 'hsn_code', None) or '').strip()
            or (getattr(prod, 'hsn_code', None) or '').strip()
            or (getattr(parent, 'hsn_code', None) or '').strip()
            or (getattr(pos_it, 'hsn_code', None) or '').strip()
            or 'EXEMPT'
        )
        if gst_rate <= Decimal('0.00') and hsn_code == 'EXEMPT':
            hsn_code = '0000'

        if gst_rate > Decimal('0.00'):
            divisor = Decimal('1.00') + (gst_rate / Decimal('100.00'))
            taxable = (net_line / divisor).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            total_tax = (net_line - taxable).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            cgst = (total_tax / Decimal('2')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            sgst = (total_tax - cgst).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        else:
            taxable = net_line
            total_tax = Decimal('0.00')
            cgst = Decimal('0.00')
            sgst = Decimal('0.00')

        key = (hsn_code, str(gst_rate))
        if key not in groups:
            groups[key] = {
                'hsn_code': hsn_code,
                'gst_rate': float(gst_rate),
                'cgst_rate': float((gst_rate / Decimal('2')).quantize(Decimal('0.01'))),
                'sgst_rate': float((gst_rate / Decimal('2')).quantize(Decimal('0.01'))),
                'taxable_value': Decimal('0.00'),
                'cgst_amount': Decimal('0.00'),
                'sgst_amount': Decimal('0.00'),
                'total_tax': Decimal('0.00'),
                'gross_total': Decimal('0.00'),
            }

        g = groups[key]
        g['taxable_value'] += taxable
        g['cgst_amount'] += cgst
        g['sgst_amount'] += sgst
        g['total_tax'] += total_tax
        g['gross_total'] += net_line

    slabs = []
    tot_taxable = Decimal('0.00')
    tot_cgst = Decimal('0.00')
    tot_sgst = Decimal('0.00')
    tot_gst = Decimal('0.00')

    for _, g in sorted(groups.items(), key=lambda kv: (float(kv[0][1]), kv[0][0])):
        tot_taxable += g['taxable_value']
        tot_cgst += g['cgst_amount']
        tot_sgst += g['sgst_amount']
        tot_gst += g['total_tax']
        slabs.append({
            'hsn_code': g['hsn_code'],
            'gst_rate': g['gst_rate'],
            'cgst_rate': g['cgst_rate'],
            'sgst_rate': g['sgst_rate'],
            'taxable_value': float(g['taxable_value'].quantize(Decimal('0.01'))),
            'cgst_amount': float(g['cgst_amount'].quantize(Decimal('0.01'))),
            'sgst_amount': float(g['sgst_amount'].quantize(Decimal('0.01'))),
            'total_tax': float(g['total_tax'].quantize(Decimal('0.01'))),
            'gross_total': float(g['gross_total'].quantize(Decimal('0.01'))),
        })

    return {
        'gst_enabled': True,
        'slabs': slabs,
        'total_taxable': float(tot_taxable.quantize(Decimal('0.01'))),
        'total_cgst': float(tot_cgst.quantize(Decimal('0.01'))),
        'total_sgst': float(tot_sgst.quantize(Decimal('0.01'))),
        'total_gst': float(tot_gst.quantize(Decimal('0.01'))),
    }
