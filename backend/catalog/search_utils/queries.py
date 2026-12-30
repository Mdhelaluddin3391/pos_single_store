import re
from django.db.models import Q, Case, When, Value, IntegerField
try:
    from django.contrib.postgres.search import TrigramSimilarity
    HAS_POSTGRES_TRIGRAM = True
except ImportError:
    HAS_POSTGRES_TRIGRAM = False

from .synonyms import GROCERY_SYNONYMS
from .tokenizer import clean_search_term, extract_search_tokens


def build_advanced_search_query(q):
    """
    Builds a high-precision Django Q filter for searching products across:
    - Product Name
    - Brand Name
    - Category & Subcategory / Parent Category Name
    - Search Keywords (admin tags)
    - Physical Barcode & SKU
    - Variant Pack Sizes & Barcodes (Deep Variant Lookup)
    - Description (with low precedence)
    - Grocery Synonyms (Hinglish expansion)
    """
    tokens, clean_q = extract_search_tokens(q)
    if not tokens:
        return Q()

    combined_query = Q()

    for term in tokens:
        # 1. Base field matches for this token
        term_filter = (
            Q(name__icontains=term) |
            Q(sku__icontains=term) |
            Q(barcode__icontains=term) |
            Q(brand__name__icontains=term) |
            Q(category__name__icontains=term) |
            Q(category__parent__name__icontains=term) |
            Q(search_keywords__icontains=term) |
            Q(variant_group__icontains=term) |
            Q(variant_label__icontains=term) |
            Q(variants__name__icontains=term) |
            Q(variants__barcode__icontains=term) |
            Q(variants__sku__icontains=term) |
            Q(variants__variant_label__icontains=term) |
            Q(description__icontains=term)
        )

        # 2. Synonym expansion for this token
        synonyms = GROCERY_SYNONYMS.get(term, [])
        synonym_filter = Q()
        for syn in synonyms:
            synonym_filter |= (
                Q(name__icontains=syn) |
                Q(brand__name__icontains=syn) |
                Q(category__name__icontains=syn) |
                Q(search_keywords__icontains=syn) |
                Q(variants__name__icontains=syn)
            )

        if synonym_filter:
            combined_query &= (term_filter | synonym_filter)
        else:
            combined_query &= term_filter

    # 3. If multi-word, also match full phrase directly
    if len(tokens) > 1:
        phrase_filter = (
            Q(name__icontains=clean_q) |
            Q(sku__icontains=clean_q) |
            Q(barcode__icontains=clean_q) |
            Q(search_keywords__icontains=clean_q) |
            Q(variant_group__icontains=clean_q) |
            Q(variant_label__icontains=clean_q) |
            Q(brand__name__icontains=clean_q) |
            Q(category__name__icontains=clean_q) |
            Q(variants__name__icontains=clean_q)
        )
        combined_query |= phrase_filter

    return combined_query


def build_fuzzy_search_query(q, similarity_threshold=0.28):
    """
    PostgreSQL pg_trgm fuzzy matching fallback for spelling mistakes.
    e.g. 'amull' matches 'Amul', 'biskit' matches 'Biscuit', 'magi' matches 'Maggi'.
    """
    clean_q = clean_search_term(q)
    if not clean_q or not HAS_POSTGRES_TRIGRAM:
        return Q()

    return (
        Q(name__trigram_similar=clean_q) |
        Q(brand__name__trigram_similar=clean_q) |
        Q(search_keywords__trigram_similar=clean_q)
    )


def get_did_you_mean_suggestion(q):
    """
    Computes closest Brand or Product name auto-correction for typos.
    Returns suggested string (e.g. 'Amul', 'Maggi') or None.
    """
    clean_q = clean_search_term(q)
    if not clean_q or len(clean_q) < 3 or not HAS_POSTGRES_TRIGRAM:
        return None

    from catalog.models import Product, Brand
    from django.db import transaction

    # 1. Check Brand trigram similarity
    try:
        with transaction.atomic():
            best_brand = (
                Brand.objects.all()
                .annotate(similarity=TrigramSimilarity('name', clean_q))
                .filter(similarity__gte=0.38)
                .order_by('-similarity')
                .first()
            )
        if best_brand and best_brand.name.lower() != clean_q:
            return best_brand.name
    except Exception:
        pass

    # 2. Check Product name trigram similarity
    try:
        with transaction.atomic():
            best_prod = (
                Product.objects.filter(sku_status='LIVE', is_active=True)
                .annotate(similarity=TrigramSimilarity('name', clean_q))
                .filter(similarity__gte=0.35)
                .order_by('-similarity')
                .first()
            )
        if best_prod and best_prod.name.lower() != clean_q:
            # Return either brand if available, or first 2-3 words of product
            words = best_prod.name.split()[:3]
            return " ".join(words)
    except Exception:
        pass

    return None


def build_relevance_annotation(q):
    """
    Weighted scoring formula (Amazon/Blinkit grade):
    1. Exact Name match -> 100
    2. Exact SKU / Barcode -> 98
    3. Name Starts With -> 90
    4. SKU / Barcode Starts With -> 88
    5. Word Boundary in Name Starts With (e.g. 'Fresh Mango' matches 'man') -> 85
    6. Exact Brand Name -> 82
    7. Word Boundary in Brand Starts With -> 78
    8. Name Contains query -> 70
    9. Barcode / SKU Contains -> 65
    10. Brand Contains -> 60
    11. Category Starts With / Word Boundary -> 55
    12. Category Contains -> 50
    13. Variant Name / Barcode Contains -> 45
    14. Search Keywords Contains -> 40
    15. Description Contains -> 25 (searches description while prioritizing name/brand)
    Default fallback -> 10
    """
    clean_q = clean_search_term(q)
    if not clean_q:
        return Value(10, output_field=IntegerField())

    word_boundary_pattern = r'(^|\s)' + re.escape(clean_q)

    return Case(
        When(name__iexact=clean_q, then=Value(100)),
        When(sku__iexact=clean_q, then=Value(98)),
        When(barcode__iexact=clean_q, then=Value(98)),
        When(name__istartswith=clean_q, then=Value(90)),
        When(sku__istartswith=clean_q, then=Value(88)),
        When(barcode__istartswith=clean_q, then=Value(88)),
        When(name__iregex=word_boundary_pattern, then=Value(85)),
        When(brand__name__iexact=clean_q, then=Value(82)),
        When(brand__name__iregex=word_boundary_pattern, then=Value(78)),
        When(name__icontains=clean_q, then=Value(70)),
        When(barcode__icontains=clean_q, then=Value(65)),
        When(sku__icontains=clean_q, then=Value(65)),
        When(brand__name__icontains=clean_q, then=Value(60)),
        When(category__name__istartswith=clean_q, then=Value(55)),
        When(category__name__iregex=word_boundary_pattern, then=Value(52)),
        When(category__name__icontains=clean_q, then=Value(50)),
        When(variants__name__icontains=clean_q, then=Value(45)),
        When(variants__barcode__icontains=clean_q, then=Value(45)),
        When(search_keywords__icontains=clean_q, then=Value(40)),
        When(description__icontains=clean_q, then=Value(25)),
        default=Value(10),
        output_field=IntegerField()
    )


def extract_matched_field(product, q):
    """
    Helper to indicate why a product matched for UI badges/tooltips.
    """
    term = clean_search_term(q)
    if not term:
        return "Product"
    
    pname = (product.name or '').lower()
    sku = (product.sku or '').lower()
    bname = (product.brand.name if product.brand else '').lower()
    cname = (product.category.name if product.category else '').lower()
    keywords = (product.search_keywords or '').lower()
    desc = (product.description or '').lower()
    barcode = (product.barcode or '').lower()
    
    if term in pname:
        return "Name"
    if sku and term in sku:
        return "SKU"
    if barcode and term in barcode:
        return "Barcode"
    if bname and term in bname:
        return f"Brand: {product.brand.name}"
    if cname and term in cname:
        return f"Category: {product.category.name}"
    if keywords and term in keywords:
        return "Keywords"
    if desc and term in desc:
        return "Description"
    
    # Check child variants
    for v in product.variants.all() if hasattr(product, 'variants') else []:
        if (v.barcode and term in v.barcode.lower()) or (v.name and term in v.name.lower()):
            return "Variant Pack"
            
    return "Product"
