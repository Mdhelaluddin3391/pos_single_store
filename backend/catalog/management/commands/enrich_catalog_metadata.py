import json
import logging
from django.core.management.base import BaseCommand
from django.db import transaction
from catalog.models import Product

logger = logging.getLogger(__name__)

# CATALOG TRILINGUAL & PROFESSIONAL METADATA REPOSITORY
# English, Hinglish (Hindi in English Script), Bengali (Bengali in English Script)

# Core category / commodity base dictionaries
COMMODITY_KEYWORDS = {
    'onion': (
        "onion, onions, red onion, fresh onion, cooking onion, salad onion, fresh vegetables, mandi fresh, "
        "pyaz, pyaaz, kanda, lal pyaz, rannar pyaz, tadka pyaz, salader pyaz, "
        "peyaj, piyaz, pyaj, peyaj kolai, rannar peyaj, salader peyaj, deshi peyaj, sobji, torkari"
    ),
    'potato': (
        "potato, potatoes, fresh potato, new crop potato, regular potato, aloo, alu, french fry potato, vegetable, "
        "aloo, aalu, dum aloo, aloo bhaja, aloo chokha, tarkari, "
        "alu, gol alu, alu bhaja, alur dom, alu seddho, shobji, torkari"
    ),
    'garlic': (
        "garlic, fresh garlic, garlic cloves, garlic bulb, whole garlic, desi garlic, aromatics, "
        "lahsun, lehsan, lasun, desi lahsun, garlic paste, tadka lahsun, "
        "roshun, roson, deshi roshun, rannar roshun, bata roshun, moshla"
    ),
    'egg': (
        "egg, eggs, fresh chicken egg, farm eggs, white eggs, poultry eggs, breakfast eggs, protein, boiled egg, omelette, "
        "anda, ande, murgi ka anda, desi anda, poultry anda, boil anda, omlet, andda, "
        "dim, deshi dim, murgir dim, poach dim, dim bhaja, dim jhol, dimer torkari"
    ),
    'salt': (
        "salt, iodised salt, table salt, cooking salt, white salt, crystal salt, refined salt, "
        "namak, safed namak, khane ka namak, pisa namak, "
        "noon, nun, laban, rannar noon, torkarir noon, shada noon"
    ),
    'sugar': (
        "sugar, refined sugar, white sugar, pure sugar, sulfur free sugar, crystal sugar, "
        "chini, cheeni, shakar, sakkar, meethi chini, chai ki chini, "
        "chini, cha er chini, mishti chini, shada chini, payesh er chini, shorbot er chini"
    ),
    'mustard_oil': (
        "mustard oil, cooking oil, kachi ghani, cold pressed mustard oil, pure mustard oil, pungent oil, "
        "sarson ka tel, sarso tel, kachi ghani tel, tel, khane ka tel, tadka tel, kadwa tel, "
        "shorsher tel, shorisha tel, rannar tel, ghani tel, khanti shorsher tel, jhal tel"
    ),
    'refined_oil': (
        "refined oil, soyabean oil, cooking oil, edible vegetable oil, light cooking oil, "
        "refined tel, soyabean tel, meetha tel, khane ka refined tel, "
        "shada tel, soyabean tel, rannar shada tel, tel, halka tel"
    ),
    'ghee': (
        "desi ghee, pure cow ghee, clarified butter, aromatic ghee, danedar ghee, "
        "ghee, desi ghee, gay ka ghee, khane ka ghee, pooja ghee, "
        "khanti ghee, gorur ghee, rannar ghee, khabar ghee, bhat er ghee"
    ),
    'atta': (
        "wheat flour, chakki atta, whole wheat flour, shudh atta, 100% whole wheat, rotis, chapati, "
        "atta, aata, chakki atta, gehun ka atta, roti ka atta, "
        "ata, gom er ata, chakki ata, ruti bananor ata, deshi ata"
    ),
    'maida': (
        "refined flour, all purpose flour, maida, white flour, baking flour, paratha flour, "
        "maida, mayda, refined aata, samosa maida, "
        "mayda, maida, shada mayda, luchi bananor mayda, porota mayda"
    ),
    'sooji': (
        "semolina, sooji, suji, rava, roasted suji, golden rava, halwa sooji, upma rava, "
        "suji, sooji, rava, suji halwa, rawa, "
        "shuji, suji, halwa bananor suji, upma shuji, rosh shuji"
    ),
    'moong_dal': (
        "moong dal, split yellow moong, dhuli moong, yellow lentils, pulses, dal, protein, "
        "moong daal, peeli daal, dhuli moong, khichdi daal, "
        "mug dal, muger dal, bhaja mug dal, dal ranna, khichuri dal"
    ),
    'masoor_dal': (
        "masoor dal, red lentils, split red masoor, malka dal, pulses, dal, "
        "masoor daal, laal daal, malka masoor, tadka daal, "
        "musur dal, masoor dal, lal dal, dal ranna, torkarir dal"
    ),
    'chana_dal': (
        "chana dal, split bengal gram, yellow gram dal, pulses, dal, "
        "chana daal, chane ki daal, tadka chana, "
        "cholar dal, chana dal, luchi cholar dal, dal ranna"
    ),
    'kala_chana': (
        "kala chana, brown chickpeas, desi chickpeas, whole black gram, whole chana, "
        "kala chana, desi chana, chana masala, ghooghni chana, "
        "kalo chola, deshi chola, chola bhaja, cholar ghugni"
    ),
    'white_peas': (
        "white peas, safed matar, dry white peas, ghugni peas, white vatana, "
        "safed matar, matar chole, ghugni matar, sukha matar, "
        "shada motor, motor chuti, ghugnir motor, motor dal"
    ),
    'rice': (
        "rice, steam rice, sona masoori, bpt arham, white rice, daily cooking rice, "
        "chawal, bhat, steam chawal, sona masoori chawal, rojana chawal, "
        "chal, chaul, bhat er chal, sona masuri chal, rannar chal, shada bhat"
    ),
    'tea': (
        "tea, ctc leaf tea, black tea, garden fresh tea, premium tea, kadak chai, "
        "chai, chai patti, doodh chai, kadak chai, patti, chaipatti, "
        "cha, cha pata, doodh cha, lal cha, likar cha, ctc cha pata, shokal er cha"
    ),
    'dairy_whitener': (
        "dairy whitener, milk powder, tea creamer, coffee whitener, instant milk powder, "
        "doodh powder, chai ka powder, milk whitener, sookha doodh, "
        "dudher powder, cha er powder, guro dudh, instant dudh"
    ),
    'toothpaste': (
        "toothpaste, tooth paste, dental cream, cavity protection, fresh breath, oral care, teeth whitening, "
        "dant manjan, daat paste, danto ka paste, daat saaf karne wala, manjan, daant brush, "
        "dat majar paste, dater paste, dat saf kora paste, dater majan, dat ghoshar paste"
    ),
    'toothbrush': (
        "toothbrush, tooth brush, dental brush, soft bristle brush, sensitive brush, tongue cleaner, "
        "dant saaf karne wala brush, daat brush, danto ka brush, brush, "
        "dat majar brush, dater brush, dat ghosha brush, brush"
    ),
    'soap': (
        "soap, bathing soap, body bar, toilet soap, beauty bar, cleansing soap, moisturising soap, "
        "sabun, nahane ka sabun, nahane wala sabun, body sabun, safai sabun, "
        "saban, snaner saban, gaye makhar saban, snan saban, sharir dhowar saban"
    ),
    'detergent': (
        "detergent, washing powder, laundry detergent, clothes wash powder, fabric wash, detergent bar, "
        "kapde dhone ka sabun, kapda safai powder, surf, washing powder, detergent sabun, "
        "kapor kachar saban, kapor dhowar powder, surf, washing powder, luga kachar saban"
    ),
    'dishwash': (
        "dishwash bar, dishwashing soap, lemon dishwash, dish scrub, dish paste, utensil cleaner, "
        "bartan dhone ka sabun, bartan safai bar, dishwash bar, bartan paste, "
        "bason majar saban, bason dhowar saban, thala bason safai, dishwash tub"
    ),
    'shampoo': (
        "shampoo, hair shampoo, anti dandruff shampoo, hair cleanser, hair wash, scalp care, "
        "shampoo, baal dhone ka shampoo, dandruff shampoo, bal safai shampoo, "
        "chuler shampoo, mathar shampoo, chul dhowar shampoo, matha porishkar, dandruff shampoo"
    ),
    'hair_oil': (
        "hair oil, hair fall control oil, non sticky hair oil, amla hair oil, coconut hair oil, "
        "chuler tel, mathar tel, kesh tel, chul pora bondho tel, "
        "baal ka tel, sar me lagane wala tel, thanda tel, amla tel, nariyal tel"
    ),
    'face_wash': (
        "face wash, foaming face wash, skin cleanser, oil control face wash, gentle face wash, "
        "face wash, chehra dhone wala, muh dhone ka facewash, skin saaf karne wala, "
        "mukh dhowar face wash, chehra porishkar, mukh porishkar facewash"
    ),
    'biscuit': (
        "biscuits, cookies, butter biscuits, glucose biscuits, crackers, digestive biscuits, tea time snack, "
        "biskit, biskoot, chai biskoot, meetha biskit, biscuit packet, "
        "biskut, biskit, cha er biskut, mitha biskut, tiffin biskut, biscuit"
    ),
    'noodles': (
        "noodles, instant noodles, 2 minute noodles, chowmein, pasta, macaroni, vermicelli, "
        "maggi, noodles, seviyan, chowmin, sevai, jhatpat nashta, "
        "maggi, noodles, chaumin, semai, lachcha semai, rannar semai, nasta"
    ),
    'snack': (
        "snacks, namkeen, bhujia, chips, potato chips, papad, appalam, mixture, "
        "namkeen, bhujia sev, chakhna, kurkure, chips, papad, "
        "chanachur, papor, papad, bhujia, chips, jhal nasta, tiffin snack"
    ),
    'baby_care': (
        "baby diapers, baby wipes, baby cream, baby lotion, baby powder, baby formula, infant nutrition, "
        "baccha, bache ka diaper, chote bache ka lotion, bache ka doodh, cerelac, "
        "bacchar diaper, chotoder diaper, chotoder lotion, baby cream, bacchar dudh"
    ),
    'sanitary_pad': (
        "sanitary pads, sanitary napkins, ultra thin pads, overnight pads, feminine hygiene, periods, "
        "pads, sanitary napkin, period pad, mahila pad, "
        "pad, sanitary pad, meyeder pad, periods napkin, hygiene pad"
    ),
    'pest_control': (
        "mosquito repellent, liquid vapouriser, cockroach chalk, rodenticide, pest control, rat poison, "
        "machhar marne ki machine, all out, good knight, cockroach chalk, chooha marne ki dawai, "
        "mosha mara liquid, mosha bitoron, telapoka mara chalk, idur mara bish, pest control"
    ),
    'puja': (
        "incense sticks, agarbatti, puja candles, birthday candles, wax candles, worship items, "
        "agarbatti, dhoop patti, mombatti, pooja samagri, batti, "
        "agarbati, dhup kathi, mombatti, mom bati, puja samagri, thakur er puja"
    ),
}

# Specific Parent Product Metadata Encodings: (Clean Title, Trilingual Keywords, Professional Description)
PRODUCT_SPECIFICS = {
    # Fresh Produce (Strip 'BR' and keep clean trilingual title)
    57: {
        'clean_name': "Fresh Potato / Aloo (Gol Alu)",
        'keywords': COMMODITY_KEYWORDS['potato'],
        'description': "Farm-fresh, soil-free clean potatoes (gol alu). Features smooth skin, firm texture, and balanced starch content ideal for everyday aloo bhaja, rich curries, dum aloo, and crispy snacks."
    },
    58: {
        'clean_name': "Fresh Red Onion / Pyaaz (Desi Peyaj)",
        'keywords': COMMODITY_KEYWORDS['onion'],
        'description': "Crisp, hand-sorted farm-fresh red onions featuring thin papery skins and nutrient-dense savory layers. Delivers an appetizing aroma and balanced sweet-pungent flavor essential for daily gravies, tadkas, and fresh salads."
    },
    59: {
        'clean_name': "Fresh Desi Garlic / Lahsun (Roshun)",
        'keywords': COMMODITY_KEYWORDS['garlic'],
        'description': "Aromatic desi garlic bulbs with firm, pungent cloves rich in natural allicin. Imparts robust warmth, mouth-watering fragrance, and immune-boosting depth to tadkas, curries, and medicinal preparations."
    },
    368: {
        'clean_name': "Fresh Farm Chicken Eggs",
        'keywords': COMMODITY_KEYWORDS['egg'],
        'description': "Farm-fresh, nutrient-rich chicken eggs sourced from healthy poultry farms. Packed with high-quality protein, essential vitamins, and minerals; perfect for wholesome breakfasts, curries, baking, and omelettes."
    },

    # Loose Staples & Grains (Strip 'BR' prefix)
    227: {
        'clean_name': "Double Refined Wheat Flour (Maida), 1 kg",
        'keywords': "double refined flour, maida, white wheat flour, baking flour, samosa maida, luchi maida, " + COMMODITY_KEYWORDS['maida'],
        'description': "Finely milled, silky smooth double refined wheat flour (maida) free from impurities. Yields tender, flaky crusts for luchis, bhaturas, parathas, samosas, pastries, and festive celebration delicacies."
    },
    228: {
        'clean_name': "Roasted Golden Semolina / Sooji (Rava), 1 kg",
        'keywords': "roasted sooji, suji, golden rava, semolina, roasted suji, " + COMMODITY_KEYWORDS['sooji'],
        'description': "Evenly granulated, pre-roasted golden semolina (sooji/rava). Saves cooking preparation time while ensuring lump-free, delicious suji halwa, savory vegetable upma, crispy dosas, and healthy snacks."
    },
    229: {
        'clean_name': "Premium Desi Masoor Dal (Split Red Lentils - Grade A1), 1 kg",
        'keywords': "desi masoor dal, split red lentils, malka dal, red dahl, " + COMMODITY_KEYWORDS['masoor_dal'],
        'description': "Superior Grade A1 unpolished split red masoor dal known for its quick cooking and rich dietary protein content. Blends smoothly into a creamy, comforting everyday comfort meal with jeera-ghee tadka."
    },
    230: {
        'clean_name': "Select Masoor Dal (Split Red Lentils - Z Quality), 1 kg",
        'keywords': "select masoor dal, red lentils, malka split, z quality dal, " + COMMODITY_KEYWORDS['masoor_dal'],
        'description': "Carefully graded, clean split red lentils processed to preserve natural nutrition and authentic taste. Perfect for daily family lunches, dal soups, and vegetable mixed lentil preparations."
    },
    231: {
        'clean_name': "Golden Yellow Split Moong Dal (Dhuli Moong), 1 kg",
        'keywords': "yellow moong dal, split dhuli moong, yellow lentil, moong dhal, " + COMMODITY_KEYWORDS['moong_dal'],
        'description': "Premium unpolished split yellow moong dal, naturally protein-rich and remarkably easy on digestion. Cooks quickly to a creamy, comforting consistency ideal for khichdi, baby food, and light nutritious soups."
    },
    232: {
        'clean_name': "Unpolished Split Bengal Gram (Chana Dal), 1 kg",
        'keywords': "chana dal, split bengal gram, yellow gram dal, unpolished chana, " + COMMODITY_KEYWORDS['chana_dal'],
        'description': "Nutrient-packed, unpolished split Bengal gram (chana dal) with an appetizing nutty flavor and firm texture. Essential for traditional luchi-cholar dal, rich tadkas, Gujarati dhokla, and healthy salads."
    },
    233: {
        'clean_name': "Desi Whole Brown Chickpeas (Kala Chana), 1 kg",
        'keywords': "desi kala chana, brown chickpeas, whole black chana, black gram, " + COMMODITY_KEYWORDS['kala_chana'],
        'description': "Farm-harvested whole desi brown chickpeas rich in natural iron, protein, and dietary fiber. Excellent for morning sprouts, nutritious Sunday curries, Ashtami prasad, and street-style spicy chaats."
    },
    234: {
        'clean_name': "Premium Dried White Peas (Safed Matar / Ghugni Matar), 1 kg",
        'keywords': "white peas, safed matar, ghugni matar, dry white vatana, " + COMMODITY_KEYWORDS['white_peas'],
        'description': "Clean, uniform plump dried white peas packed with wholesome plant protein. Softens to perfection when boiled, serving as the essential foundation for Kolkata street-style ghugni, chaat, and ragda patties."
    },
    235: {
        'clean_name': "Refined Pure White Sugar (Moti Dana Cheeni), 1 kg",
        'keywords': "pure white sugar, refined crystal sugar, moti dana cheeni, sulphur free sugar, " + COMMODITY_KEYWORDS['sugar'],
        'description': "Sparkling clean, sparkling crystal white sugar processed without sulphur. Dissolves quickly and evenly, lending balanced sweetness to daily teas, coffees, homemade sweets, desserts, and lemonades."
    },
    240: {
        'clean_name': "Daily Steam BPT Arham White Rice (Chal / Chawal), 1 kg",
        'keywords': "bpt arham rice, steam white rice, daily cooking rice, bpt chawal, chal, chaul, " + COMMODITY_KEYWORDS['rice'],
        'description': "Well-aged, premium steam-processed BPT Arham white rice. Cooks into distinct, non-sticky, easily digestible grains that pair perfectly with daily dals, vegetable curries, and spicy gravies."
    },
    241: {
        'clean_name': "Silky Polished Sona Masoori Raw Rice (Chal / Chawal), 1 kg",
        'keywords': "sona masoori rice, silky raw rice, premium sona masuri, daily rice, chal, chaul, " + COMMODITY_KEYWORDS['rice'],
        'description': "Aromatic and lightweight medium-grain Sona Masoori raw rice. Cherished for its fluffy texture, delicate aroma, and easy digestibility; ideal for everyday family lunches and sweet rice dishes."
    },
    459: {
        'clean_name': "Sabut Moong Dal (Green Gram Whole) - Loose",
        'keywords': "sabut moong dal, green gram whole, whole moong, sprout moong, " + COMMODITY_KEYWORDS['moong_dal'],
        'description': "Wholesome, unpolished whole green moong beans bursting with dietary fiber and natural antioxidants. Superior for germinating fresh morning sprouts, wholesome dal tadkas, and traditional khichdis."
    },

    # Spices & Masala (Strip 'BR' on loose, preserve branded)
    239: {
        'clean_name': "Aromatic Fenugreek Seeds (Methi Dana), 1 kg",
        'keywords': "methi dana, fenugreek seeds, whole methi, spices, rannar moshla, methi, methi churna, digestive spice, curry tadka",
        'description': "Carefully cleaned, aromatic golden-brown fenugreek seeds (methi dana). Imparts a signature bittersweet herbal aroma to panch phoron, pickles, vegetable curries, and diabetic health infusions."
    },
    242: {
        'clean_name': "Sun-Dried Stemless Red Chillies (Guntur Mirch), 1 kg",
        'keywords': "sukhi lal mirch, stemless red chilli, guntur mirch, dried red chilli, shukno lonka, jhal lonka, tadka mirch, whole spices",
        'description': "Sun-ripened, stemless hot red chillies hand-picked for vibrant natural color and fiery heat. Essential for sizzling oil tadkas, homemade sambar powders, and authentic spicy regional curries."
    },
    460: {
        'clean_name': "Raw Peanuts / Kacha Badam (Moongfali Dana) - Loose",
        'keywords': "peanuts, raw peanuts, kacha badam, moongfali dana, groundnut seeds, roasted peanuts, chakhna, badam bhaja",
        'description': "Fresh, plump raw peanut kernels (kacha badam) rich in heart-healthy plant fats and natural protein. Great for roasting, poha, savory chutneys, chikki peanut brittles, and healthy snacking."
    },

    # Household Essentials (Strip 'BR' prefix on unbranded)
    34: {
        'clean_name': "Kitchen Gas Lighter with Stainless Steel Nozzle, 1 pc",
        'keywords': "gas lighter, kitchen lighter, stainless steel gas lighter, stove spark lighter, agun, gas jalano lighter, rasoi lighter",
        'description': "Heavy-duty piezoelectric kitchen gas lighter crafted with rust-resistant stainless steel nozzle. Produces instant, reliable sparks with every click for easy and safe stove lighting."
    },
    236: {
        'clean_name': "Classic Smokeless White Wax Household Candles, 6 pcs",
        'keywords': "white wax candles, household candles, smokeless candles, mombatti, mom bati, emergency lights, puja candle, " + COMMODITY_KEYWORDS['puja'],
        'description': "Premium dripless and smokeless pure white wax candles pack of 6 pieces. Burns with a steady, bright flame for dependable illumination during power cuts and holy puja ceremonies."
    },
    237: {
        'clean_name': "Heavy Duty Eco-Friendly Reusable Grocery Shopping Bag (Medium), 1 pc",
        'keywords': "grocery shopping bag, reusable bag, eco friendly thonga, tote bag, market bag, bajar er bag, sauda bag",
        'description': "Durable, tear-resistant eco-friendly reusable grocery tote bag (Medium). Designed with reinforced handles to securely carry groceries, dairy, vegetables, and pantry essentials."
    },
    336: {
        'clean_name': "Heavy Duty Eco-Friendly Reusable Grocery Shopping Bag (Large), 1 pc",
        'keywords': "grocery shopping bag, large shopping bag, eco friendly tote, market bag, bajar er boro bag, dukan bag",
        'description': "Spacious, heavy-duty reusable grocery shopping bag (Large) with reinforced cross-stitched handles. Easily accommodates heavy bulk staples, vegetables, and household cleaning supplies."
    },
    238: {
        'clean_name': "Active Clean Laundry Detergent Soap Bar, 250 g",
        'keywords': "active clean laundry bar, washing soap bar, kapde ka sabun, kapor kachar saban, " + COMMODITY_KEYWORDS['detergent'],
        'description': "Heavy-duty laundry detergent bar engineered with active stain-dissolving enzymes. Effectively tackles tough grease, soil, and collar grime on daily fabrics while remaining gentle on hands."
    },
    475: {
        'clean_name': "Multi-Colour Wax Birthday & Celebration Candles (Pack of 6) - Set A",
        'keywords': "birthday candles, multi colour candles, celebration candles, mombatti, rangin mombatti, cake candle, " + COMMODITY_KEYWORDS['puja'],
        'description': "Bright and cheerful multi-coloured wax candles pack of 6 pieces. Features steady burning wicks ideal for birthday cakes, festive celebrations, Diwali, and home decorations."
    },
    476: {
        'clean_name': "Multi-Colour Wax Birthday & Celebration Candles (Pack of 6) - Set B",
        'keywords': "birthday candles, colourful candles, celebration wax candles, mombatti, mom bati, cake candle, " + COMMODITY_KEYWORDS['puja'],
        'description': "Vibrant decorative celebration wax candles pack of 6 pieces. Designed for smoke-free, reliable illumination for cakes, parties, and joyous festive occasions."
    },

    # Oral Care (Colgate, Sensodyne, Pepsodent, etc.)
    19: {
        'clean_name': "Colgate Strong Teeth Anticavity Toothpaste (Pocket Pack), 18 g",
        'keywords': "colgate, colgate strong teeth, pocket pack, anticavity toothpaste, calcium toothpaste, " + COMMODITY_KEYWORDS['toothpaste'],
        'description': "India's dentist-recommended anticavity toothpaste with Amino Shakti formula in a compact pocket pack. Adds natural calcium to tooth enamel to provide 2x greater resistance against cavity-causing sweet acids."
    },
    22: {
        'clean_name': "Colgate MaxFresh UltraFreeze Spicy Fresh Gel Toothpaste, 42 g",
        'keywords': "colgate maxfresh, red gel paste, spicy fresh toothpaste, cooling crystals, fresh breath, " + COMMODITY_KEYWORDS['toothpaste'],
        'description': "Invigorating red gel toothpaste loaded with cooling crystals that dissolve while brushing. Delivers an intense wave of icy spicy freshness that keeps breath feeling revitalized for hours."
    },
    23: {
        'clean_name': "Colgate Strong Teeth Anticavity Toothpaste, 40 g",
        'keywords': "colgate, colgate strong teeth, anticavity toothpaste, white paste, amino shakti, " + COMMODITY_KEYWORDS['toothpaste'],
        'description': "India's trusted oral care formula engineered with Amino Shakti technology. Fortifies tooth enamel with essential minerals to prevent decay, fight plaque, and keep family smiles healthy."
    },
    24: {
        'clean_name': "Colgate Cibaca Anticavity Mint Toothpaste, 175 g",
        'keywords': "colgate cibaca, cibaca toothpaste, mint toothpaste, family paste, anticavity, " + COMMODITY_KEYWORDS['toothpaste'],
        'description': "Economical family fluoride toothpaste formulated with cooling mint extract. Cleans plaque, strengthens teeth against enamel decay, and maintains fresh, confident breath all day long."
    },
    70: {
        'clean_name': "Colgate Super Flexi Clean Medium Toothbrush, 1 pc",
        'keywords': "colgate super flexi, flexi brush, medium bristle brush, flexible neck, " + COMMODITY_KEYWORDS['toothbrush'],
        'description': "Ergonomic toothbrush featuring a flexible neck and multi-height bristles. Flexes to comfortably reach tight dental crevices and clean food particles without hurting sensitive gums."
    },
    71: {
        'clean_name': "Colgate ZigZag Multi-Angle Bristle Medium Toothbrush, 1 pc",
        'keywords': "colgate zigzag, zig zag brush, multi angle bristles, tongue cleaner brush, " + COMMODITY_KEYWORDS['toothbrush'],
        'description': "Advanced oral hygiene toothbrush engineered with multi-angled cross bristles. Glides between teeth to remove deep-seated plaque while the soft rear tongue cleaner eliminates odor-causing bacteria."
    },
    78: {
        'clean_name': "Colgate Extra Soft Kids Toothbrush (Ages 2-5), 1 pc",
        'keywords': "colgate kids brush, children toothbrush, extra soft baby brush, chotoder brush, " + COMMODITY_KEYWORDS['toothbrush'],
        'description': "Specially designed toddler toothbrush featuring ultra-soft cushioned bristles and a small rounded head. Gently cleans tender milk teeth and protects delicate gums with a fun cartoon grip handle."
    },
    128: {
        'clean_name': "Candy Cop Cavity Fighter Bubblegum Toothpaste with Free Toothbrush, 70 g",
        'keywords': "candy cop, abbott kids toothpaste, bubblegum paste, pediatric cavity fighter, kids free brush, " + COMMODITY_KEYWORDS['toothpaste'],
        'description': "Advanced pediatric anticavity toothpaste by Abbott formulated with bioavailable calcium to remineralize young teeth. Child-approved bubblegum flavor includes a complimentary ergonomic kids toothbrush."
    },
    152: {
        'clean_name': "Sensodyne Cross Care Soft Bristle Toothbrush for Sensitive Teeth, 1 pc",
        'keywords': "sensodyne cross care, sensitive toothbrush, soft bristle brush, dentist toothbrush, " + COMMODITY_KEYWORDS['toothbrush'],
        'description': "Dentist-recommended sensitive toothbrush crafted with angled ultra-soft bristles and a compact head. Cleans vulnerable enamel and receded gum margins thoroughly without triggering sensitivity pain."
    },
    153: {
        'clean_name': "Sensodyne Daily Care Soft Bristle Toothbrush for Sensitive Teeth, 1 pc",
        'keywords': "sensodyne daily care, sensitive toothbrush, soft bristle brush, micro fine bristles, " + COMMODITY_KEYWORDS['toothbrush'],
        'description': "Gentle everyday toothbrush designed with silky-soft micro-fine bristles. Provides non-abrasive plaque removal around hypersensitive tooth areas and along fragile gum lines."
    },
    359: {
        'clean_name': "Pepsodent Kiddy Extra Soft Gentle Bristles Kids Toothbrush, 1 pc",
        'keywords': "pepsodent kiddy, kids toothbrush, extra soft gentle bristles, children brush, " + COMMODITY_KEYWORDS['toothbrush'],
        'description': "Vibrant kids toothbrush equipped with extra-soft rounded bristles and a suction cup stand. Gently lifts sugar acids and plaque from milk teeth without scratching tender enamel."
    },

    # Soaps & Bathing (Dettol, Lifebuoy, Lux, Vivel)
    20: {
        'clean_name': "Dettol Original Germ Protection Bathing Soap Bar, 40 g",
        'keywords': "dettol, dettol original, germ protection soap, antibacterial soap, bathing bar, " + COMMODITY_KEYWORDS['soap'],
        'description': "Iconic pine-fragranced antiseptic bathing soap bar trusted by millions. Protects against 99.9% of everyday illness-causing germs while leaving skin feeling clean, sanitized, and invigorated."
    },
    21: {
        'clean_name': "Lifebuoy Total Germ Protection Soap Bar, 42 g",
        'keywords': "lifebuoy, lifebuoy total, red soap, germ protection bar, antibacterial soap, " + COMMODITY_KEYWORDS['soap'],
        'description': "Fast-acting antibacterial soap bar powered by Active Silver Shield formula. Delivers robust germ protection for the entire family, washing away bacteria, sweat, and dirt in one lather."
    },
    17: {
        'clean_name': "Lux Advanced Radiant Glow Velvet Touch Soap Bar with Jasmine Oil, 40 g",
        'keywords': "lux, lux velvet touch, radiant glow soap, jasmine oil soap, beauty bar, " + COMMODITY_KEYWORDS['soap'],
        'description': "Enriching beauty soap infused with delicate French Jasmine flower essence and nourishing almond oil. Creates a luxurious, fragrant lather that leaves skin velvety smooth and softly scented."
    },
    18: {
        'clean_name': "Lux Velvet Rose Glow Soap with Vitamin C & E, 100 g",
        'keywords': "lux velvet rose, rose glow soap, vitamin c and e, beauty soap, pink lux, " + COMMODITY_KEYWORDS['soap'],
        'description': "Pampering beauty bathing bar enriched with natural rose water extract and antioxidant vitamins C & E. Gently cleanses to unveil a radiant, petal-soft pink glow and enduring floral scent."
    },
    72: {
        'clean_name': "Vivel Aloe Vera Satin Soft Skin Bathing Soap Bar, 40 g",
        'keywords': "vivel, vivel aloe vera, satin soft soap, moisturizing soap, green soap, " + COMMODITY_KEYWORDS['soap'],
        'description': "Nourishing bathing bar loaded with pure aloe vera and rich vitamin E. Deeply hydrates dry skin layers, keeping your skin soft, supple, and comfortably nourished through daily showers."
    },
    73: {
        'clean_name': "Vivel Lime & Aloe Vera Bathing Soap Bar, 40 g",
        'keywords': "vivel lime, lime and aloe vera, fresh soap, citrus bathing bar, cooling soap, " + COMMODITY_KEYWORDS['soap'],
        'description': "Refreshing citrus bathing bar formulated with invigorating lime zest and soothing aloe vera. Re-energizes tired senses, eliminates body odor, and leaves skin feeling crisp and clean."
    },

    # Hair Care & Oils
    14: {
        'clean_name': "Parachute Advansed Gold Pure Coconut Hair Oil, 45 ml",
        'keywords': "parachute coconut oil, parachute advansed gold, pure coconut oil, chuler tel, mathar tel, " + COMMODITY_KEYWORDS['hair_oil'],
        'description': "100% pure coconut hair oil fortified with vitamin E. Penetrates 10 layers deep into the hair shaft to nourish roots from within, reducing hair breakage and adding glossy strength."
    },
    15: {
        'clean_name': "Parachute Advansed Jasmine Non-Sticky Coconut Hair Oil with Vitamin E, 45 ml",
        'keywords': "parachute jasmine, non sticky hair oil, jasmine scented oil, light hair oil, " + COMMODITY_KEYWORDS['hair_oil'],
        'description': "Lightweight, non-sticky coconut hair oil enriched with aromatic jasmine extracts and vitamin E. Nourishes hair without greasiness, leaving locks soft, silky, and sweetly fragrant."
    },
    16: {
        'clean_name': "Nihar Naturals Shanti Amla & Methi Hair Oil, 43 ml",
        'keywords': "nihar naturals, shanti amla, methi hair oil, hair fall control oil, non sticky amla oil, " + COMMODITY_KEYWORDS['hair_oil'],
        'description': "Herbal hair oil formulated with natural amla and methi extracts. Strengthens brittle strands, controls excessive hair fall, and imparts natural dark luster with non-greasy lightness."
    },
    46: {
        'clean_name': "Clinic Plus Strong & Long Health Shampoo with Egg Protein, 6 ml",
        'keywords': "clinic plus, strong and long shampoo, egg protein shampoo, daily shampoo, sachet shampoo, " + COMMODITY_KEYWORDS['shampoo'],
        'description': "Nourishing daily hair shampoo infused with natural milk and egg protein. Strengthens hair strands from root to tip, preventing breakage and promoting long, thick, and resilient locks."
    },
    47: {
        'clean_name': "Head & Shoulders Charcoal Deep Clean Anti-Dandruff Shampoo, 5.7 ml",
        'keywords': "head and shoulders, charcoal shampoo, deep clean shampoo, anti dandruff sachet, " + COMMODITY_KEYWORDS['shampoo'],
        'description': "High-performance anti-dandruff shampoo powered by active charcoal. Draws out deep-seated scalp toxins, sebum, and stubborn dandruff flakes for up to 100% flake-free, fresh hair."
    },
    48: {
        'clean_name': "Head & Shoulders Daily Cool Menthol Anti-Dandruff Shampoo, 5.7 ml",
        'keywords': "head and shoulders, cool menthol shampoo, cooling shampoo, menthol dandruff shampoo, " + COMMODITY_KEYWORDS['shampoo'],
        'description': "Invigorating anti-dandruff shampoo infused with cooling menthol crystals. Soothes itchy scalps with an icy sensation while effectively eliminating visible dandruff flakes."
    },
    360: {
        'clean_name': "Dove Intensive Repair Deep Nourishment Damage Therapy Shampoo, 6 ml",
        'keywords': "dove, dove intensive repair, damage therapy shampoo, keratin actives shampoo, moisturizing shampoo, " + COMMODITY_KEYWORDS['shampoo'],
        'description': "Restorative hair therapy shampoo enriched with Nutri-Keratin actives. Repairs surface damage, revitalizes dry or heat-stressed hair, and leaves hair 5x smoother and tang-free."
    },
    361: {
        'clean_name': "Sunsilk Stunning Black Shine Shampoo with Amla & Pearl Protein, 6 ml",
        'keywords': "sunsilk, stunning black shine, amla pearl shampoo, black shine sachet, " + COMMODITY_KEYWORDS['shampoo'],
        'description': "Shine-enhancing hair shampoo co-created with hair specialists, featuring amla oil and pearl protein. Revives dull black hair, imparting a deep, healthy mirror-like gloss from morning to night."
    },

    # Laundry & Cleaning (Surf Excel, Harpic, Lizol, Vim, Exo)
    26: {
        'clean_name': "Surf Excel Easy Wash Detergent Powder, 70 g",
        'keywords': "surf excel, easy wash detergent, washing powder, laundry powder, sachet surf, " + COMMODITY_KEYWORDS['detergent'],
        'description': "Premium detergent powder engineered with active micro-cleaners. Effortlessly lifts tough stains like mud, tea, and curry with minimal scrubbing, keeping clothes vibrant and fresh."
    },
    27: {
        'clean_name': "Surf Excel Easy Wash Detergent Powder, 500 g",
        'keywords': "surf excel, easy wash detergent, 500g surf excel, washing powder, stain remover, " + COMMODITY_KEYWORDS['detergent'],
        'description': "Super-fine laundry detergent powder formulated to dissolve swiftly in water. Reaches deep within fabric weaves to remove hard stains while preserving fabric softness and bright colors."
    },
    69: {
        'clean_name': "Exo Anti-Bacterial Ginger Touch Dishwash Bar, 70 g",
        'keywords': "exo dishwash bar, ginger touch, antibacterial dish bar, bartan sabun, " + COMMODITY_KEYWORDS['dishwash'],
        'description': "Antibacterial dishwashing bar formulated with active ginger extracts and Cyclozan. Sanitizes cookware and utensils against harmful germs while stripping greasy residues without softening in water."
    },
    79: {
        'clean_name': "Vim Dishwash Bar with Power of 100 Lemons, 155 g",
        'keywords': "vim bar, vim dishwash, power of 100 lemons, green dish bar, bartan sabun, " + COMMODITY_KEYWORDS['dishwash'],
        'description': "India's #1 dishwashing bar infused with the concentrated degreasing power of 100 lemons. Cuts through burnt oil, starch, and tough masala stains on stainless steel and non-stick pans effortlessly."
    },
    428: {
        'clean_name': "Harpic Power Plus 10X Total Clean Toilet Cleaner (500ml)",
        'keywords': "harpic, harpic power plus, 10x total clean, toilet cleaner, disinfectant liquid, latrine cleaner, bathroom cleaner, toilet safai, bathroom dhowar liquid",
        'description': "Thick disinfectant toilet cleaning liquid with 10X superior action. Clings to bowl surfaces to eliminate yellow stains, limescale, and 99.9% of bacteria, leaving toilets sparkling clean and deodorized."
    },
    93: {
        'clean_name': "Lizol Citrus Surface Cleaner & Disinfectant Floor Cleaner, 500 ml",
        'keywords': "lizol, lizol citrus, floor cleaner, surface disinfectant, yellow lizol, floor cleaner liquid, meje porishkar, ghor pochar liquid",
        'description': "Hospital-grade disinfectant surface cleaner with fresh citrus fragrance. Kills 99.9% of illness-causing germs across tiles, marbles, and kitchen counters, keeping floors spotless and safe for kids."
    },

    # Biscuits & Cookies (Britannia, Bisk Farm, Sunfeast)
    416: {
        'clean_name': "Britannia Marie Gold Biscuits (298.6g)",
        'keywords': "britannia marie gold, marie biscuit, tea biscuit, crispy marie, light biscuit, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Classic crisp and light wheat biscuits enriched with 10 essential vitamins and minerals. The timeless teatime companion designed for the perfect, comforting cup of milk tea."
    },
    418: {
        'clean_name': "Bisk Farm Eat-Fit Digestive 100% Atta Biscuits (175g)",
        'keywords': "bisk farm, eat fit digestive, 100 percent atta biscuit, high fibre biscuit, digestive, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Wholesome digestive biscuits baked with 100% whole wheat atta and natural dietary fiber. Satiating and healthy choice with zero trans fats, ideal for guilt-free evening tea dips."
    },
    419: {
        'clean_name': "Britannia NutriChoice Sugar Free Cracker Biscuits (295g)",
        'keywords': "britannia nutrichoice, sugar free cracker, cream cracker, light cracker, diabetic biscuit, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Crispy, golden-baked sugar-free cracker biscuits with zero added sugar and zero trans fats. An exquisite savory bite that pairs deliciously with tea, coffee, or creamy cheese spreads."
    },
    420: {
        'clean_name': "Britannia Milk Bikis Biscuits (190.5g)",
        'keywords': "britannia milk bikis, milk bikis, milk biscuit, kids biscuit, glucose biscuit, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Beloved family milk biscuits enriched with the goodness of milk, vitamin D, and calcium. Contains zero maida to deliver healthy, energy-boosting crunch for growing kids."
    },
    421: {
        'clean_name': "Sunfeast Bounce Choco Crème Biscuits (25g)",
        'keywords': "sunfeast bounce, choco creme, chocolate cream biscuit, kids cream biscuit, bounce biscuit, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Decadent sandwich biscuits filled with velvety, rich chocolate cream. Delivers a delightful dual burst of crispy biscuit crunch and smooth cocoa sweetness in every bite."
    },
    422: {
        'clean_name': "Britannia Good Day Butter Cookies (34.5g)",
        'keywords': "britannia good day, good day butter, butter cookies, smiling cookies, cashews butter, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Rich, buttery cookies baked to golden perfection with cheerful signature smile ridges. Melts delightfully in the mouth with an inviting aroma of sweet dairy butter."
    },
    436: {
        'clean_name': "Britannia Good Day Butter Cookies (200g + 48g Extra)",
        'keywords': "britannia good day, good day butter value pack, butter cookies, family pack cookies, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Value family pack of rich Britannia Good Day butter cookies with generous extra weight. Baked with creamy butter to spread happiness and sweet indulgent crunch across any tea session."
    },
    437: {
        'clean_name': "Bisk Farm The Top Butter Munch Biscuits (214g)",
        'keywords': "bisk farm the top, butter munch, crispy salted biscuits, sweet and salty biscuit, munch biscuit, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Irresistible buttery crackers featuring a delicate balance of sweet and savory notes. Golden-baked and airy-light, offering a melt-in-mouth crunch for afternoon snack breaks."
    },
    417: {
        'clean_name': "Bisk Farm Ruskit Dry Cake (100g)",
        'keywords': "bisk farm, ruskit, dry cake, cake rusk, tea toast, crispy cake, toast biscuit, " + COMMODITY_KEYWORDS['biscuit'],
        'description': "Double-baked crispy cake rusk infused with warm cardamom and vanilla notes. Crisp, crunchy, and satisfying when dipped in hot spiced chai or coffee."
    },

    # Packaged Food & Noodles
    447: {
        'clean_name': "Maggi 2-Minute Masala Instant Noodles (48g)",
        'keywords': "maggi, maggi noodles, 2 minute noodles, instant noodles, masala noodles, maggi masala, " + COMMODITY_KEYWORDS['noodles'],
        'description': "India's favorite instant noodles infused with signature blend of 10 roasted aromatic spices. Ready in just 2 minutes to satisfy hunger cravings with unmatched comforting savory goodness."
    },
    56: {
        'clean_name': "Chef's Basket 100% Suji Macaroni Pasta (Zero Maida), 85 g",
        'keywords': "chefs basket, suji macaroni, zero maida pasta, semolina macaroni, healthy pasta, " + COMMODITY_KEYWORDS['noodles'],
        'description': "Guilt-free macaroni pasta made from 100% durum wheat semolina (suji) with zero maida. Holds sauce and cheese beautifully while cooking to an authentic Italian al dente texture."
    },
    438: {
        'clean_name': "Royal Fast Cook Plain Chow Noodles (160g)",
        'keywords': "royal chow, plain chow noodles, chowmein noodles, chinese noodles, hakka chow, " + COMMODITY_KEYWORDS['noodles'],
        'description': "High-grade non-sticky dried chowmein noodles engineered for quick, even boiling. The perfect base for restaurant-style street Hakka chowmein, vegetable stir-fries, and spicy egg noodles."
    },
    452: {
        'clean_name': "Bambino Moments Seviyan Thin & Roasted (60g)",
        'keywords': "bambino, roasted seviyan, thin vermicelli, roasted vermicelli, kheer semai, " + COMMODITY_KEYWORDS['noodles'],
        'description': "Finely roasted golden durum wheat vermicelli (seviyan). Ready to cook without extra roasting, turning effortlessly into mouth-watering creamy kheer, seviyan upma, or festive sheer khurma."
    },
    453: {
        'clean_name': "Pran Lachcha Semai Fried Vermicelli (200g)",
        'keywords': "pran, lachcha semai, fried vermicelli, eid semai, sweet lachcha, dessert vermicelli, " + COMMODITY_KEYWORDS['noodles'],
        'description': "Crispy, golden-fried fine vermicelli noodles crafted specially for celebratory milk desserts. Absorbs hot sweetened milk and dry fruits instantly to produce rich, festive lachcha semai."
    },

    # Dairy & Breakfast (Amul, Dabur, Prayag)
    439: {
        'clean_name': "Amul Taaza Homogenised Toned Milk, 500 ml",
        'keywords': "amul taaza, toned milk, uht milk, homogenised milk, cow milk, packet milk, " + COMMODITY_KEYWORDS['tea'] + ", " + COMMODITY_KEYWORDS['dairy_whitener'],
        'description': "Pure homogenised toned milk processed with ultra-high temperature (UHT) technology for zero bacterial contamination. Delicious, nutritious, and convenient without requiring boiling before consumption."
    },
    445: {
        'clean_name': "Amul Pasteurised Table Butter School Pack (100g - 10 pcs)",
        'keywords': "amul butter, table butter, salted butter, school pack, utterly butterly delicious, butter blisters, makhon, makhan, bhat makhan, bread butter",
        'description': "Iconic utterly butterly delicious Amul pasteurised salted butter in convenient single-serve 10g portion blisters. Ideal for school lunchboxes, hot toast, fluffy parathas, and on-the-go breakfasts."
    },
    449: {
        'clean_name': "Dabur 100% Pure Honey (100g)",
        'keywords': "dabur honey, pure honey, natural honey, sundarban honey, immunity honey, madhu, modhu, shudho modhu, warm water honey, weight loss",
        'description': "100% pure natural honey compliant with international purity standards. A natural source of energy and antioxidants that enhances morning warm lemon water, milk, herbal teas, and pancakes."
    },
    457: {
        'clean_name': "Prayag Malai Paneer in Brine (200g / Drained 120g)",
        'keywords': "prayag malai paneer, fresh paneer, cottage cheese, paneer in brine, soft paneer, paneer block, matar paneer, shahi paneer, chhana",
        'description': "Creamy, melt-in-mouth malai paneer preserved in sterile brine for enduring freshness and spongy texture. Ideal for rich shahi paneer gravies, paneer tikka, and wholesome protein salads."
    },

    # Edible Oils & Ghee
    36: {
        'clean_name': "Engine Brand Kachi Ghani Pure Mustard Oil (Grade 1), 480 g",
        'keywords': "engine mustard oil, engine brand tel, kachi ghani sarson tel, pure mustard oil, " + COMMODITY_KEYWORDS['mustard_oil'],
        'description': "Renowned Grade 1 cold-pressed kachi ghani mustard oil with intense natural pungency. Preserves authentic mustard seeds aromatics to deliver rich flavor to fish curries, pickles, and tadkas."
    },
    89: {
        'clean_name': "Engine Brand Kachi Ghani Pure Mustard Oil (Grade 1), 930 g",
        'keywords': "engine mustard oil 1 litre, kachi ghani sarson oil, grade 1 mustard oil, " + COMMODITY_KEYWORDS['mustard_oil'],
        'description': "Full 930g bottle of pure Grade 1 cold-pressed kachi ghani mustard oil. Brings signature sharpness, golden-yellow hue, and appetizing aroma to traditional North and East Indian cooking."
    },
    40: {
        'clean_name': "Best Choice Refined Soyabean Cooking Oil, 700 g",
        'keywords': "best choice, refined soyabean oil, light cooking oil, edible oil, " + COMMODITY_KEYWORDS['refined_oil'],
        'description': "Light, odourless refined soyabean oil fortified with vitamins A & D. Low absorption properties make it ideal for deep frying puris, sauteing fresh vegetables, and everyday family cooking."
    },
    41: {
        'clean_name': "Scooter Kachchi Ghani Pure Mustard Oil (Grade 1), 890 gm",
        'keywords': "scooter mustard oil, kachchi ghani sarson oil, scooter brand oil, " + COMMODITY_KEYWORDS['mustard_oil'],
        'description': "Traditional cold-pressed Grade 1 mustard oil known for its strong pungent aroma and clean golden color. Excellent for seasoning Bengali machher jhol, spicy meat curries, and mustard dressings."
    },
    450: {
        'clean_name': "Monorama Pure Desi Ghee (100ml / 90g)",
        'keywords': "monorama desi ghee, pure cow ghee, aromatic ghee, danedar ghee, " + COMMODITY_KEYWORDS['ghee'],
        'description': "Rich, granular (danedar) desi ghee prepared using traditional slow-churn methods. Enhances hot steamed rice, khichdi, dal tadka, and festive halwas with an irresistible nutty aroma."
    },
    474: {
        'clean_name': "Monorama Pure Desi Ghee, 50 ml",
        'keywords': "monorama desi ghee 50ml, pure ghee bottle, pocket ghee, " + COMMODITY_KEYWORDS['ghee'],
        'description': "Convenient compact bottle of pure aromatic desi ghee. Crafted to preserve rich golden granules, perfect for individual meals, sacred puja offerings, and flavorful medicinal remedies."
    },

    # Salt & Staples
    37: {
        'clean_name': "Sarvottam Pure Iodised Salt, 1 kg",
        'keywords': "sarvottam salt, iodised cooking salt, pure white salt, table salt, " + COMMODITY_KEYWORDS['salt'],
        'description': "Vacuum-evaporated pure iodised salt offering fine free-flowing granules. Guarantees essential dietary iodine for family health while enhancing the natural flavor of home-cooked meals."
    },
    38: {
        'clean_name': "Silver Plus Refined Iodised Crystal Salt, 1 kg",
        'keywords': "silver plus salt, crystal salt, refined iodised salt, gota noon, " + COMMODITY_KEYWORDS['salt'],
        'description': "High-purity refined crystal salt packed with essential iodine. Dissolves seamlessly in soups, simmering curries, and traditional pickling preparations."
    },
    39: {
        'clean_name': "Tata Salt Vacuum Evaporated Iodised Salt, 1 kg",
        'keywords': "tata salt, desh ka namak, vacuum evaporated salt, iodised salt, " + COMMODITY_KEYWORDS['salt'],
        'description': "India's benchmark 'Desh Ka Namak' - vacuum-evaporated iodised salt produced to strict quality standards. Free-flowing and pristine white, delivering balanced taste and thyroid health support."
    },
    44: {
        'clean_name': "Aashirvaad 100% Shudh Whole Wheat Chakki Atta, 1 kg",
        'keywords': "aashirvaad atta, chakki atta, shudh wheat flour, 100 whole wheat, " + COMMODITY_KEYWORDS['atta'],
        'description': "Expertly sourced whole wheat grains ground in modern chakki mills. Retains 100% natural bran and dietary fiber, yielding soft, fluffy, golden chapatis that stay moist for hours."
    },
    45: {
        'clean_name': "Fortune Nutri Rich Soya Chunks (10% Extra), 39.6 g",
        'keywords': "fortune soya chunks, nutri rich soya badi, plant protein, soya nuggets, soyabean badi, vegetarian meat, soya curry",
        'description': "100% vegetarian protein powerhouses with 52% natural protein content. Absorbs spices and gravies deeply, transforming into juicy, succulent vegetarian bites for pulao and rich curries."
    },

    # Pest Control
    415: {
        'clean_name': "KrossLines Cockroach Chalk, 1 pc",
        'keywords': "krosslines, cockroach chalk, insect chalk, cockroach killer, telapoka mara chalk, cockroach chalk pencil, " + COMMODITY_KEYWORDS['pest_control'],
        'description': "High-potency insecticidal chalk stick for easy household barrier application. Draws clear lines around sinks, cabinets, and corners to eliminate cockroaches, ants, and crawling pests on contact."
    },
    442: {
        'clean_name': "Good Knight Flash Liquid Vapouriser Refill - Lavender (45ml)",
        'keywords': "good knight, flash refill, mosquito liquid vapouriser, lavender mosquito repellent, mosha mara liquid, " + COMMODITY_KEYWORDS['pest_control'],
        'description': "Advanced mosquito repellent refill featuring intelligent Flash mode for rapid knockdown of mosquitoes. Infused with soothing lavender fragrance to ensure 60 nights of undisturbed sleep."
    },
    443: {
        'clean_name': "Ratol Bait Household Rodenticide (20g)",
        'keywords': "ratol bait, rodenticide, rat poison, rat killer cake, idur mara bish, chuha marne ki dawai, " + COMMODITY_KEYWORDS['pest_control'],
        'description': "Fast-acting ready-to-use household rodenticide bait. Formulated with enticing grain attractants to eradicate troublesome rats and mice with a single feeding."
    },

    # Baby Products & Diapers
    114: {
        'clean_name': "Himalaya Extra Soft & Gentle Herbal Baby Cream with Olive Oil, 100 ml",
        'keywords': "himalaya baby cream, herbal baby cream, olive oil baby cream, gentle cream, " + COMMODITY_KEYWORDS['baby_care'],
        'description': "Ayurvedic herbal baby cream enriched with olive oil and country mallow. Protects infant skin from dry patches, chapped cheeks, and crawler knees while maintaining natural softness."
    },
    135: {
        'clean_name': "Johnson's Natural Plant-Based Soft Baby Powder, 200 g",
        'keywords': "johnsons baby powder, baby talc, plant based powder, gentle baby powder, " + COMMODITY_KEYWORDS['baby_care'],
        'description': "Hypoallergenic plant-based baby powder made with pure cornstarch. Absorbs excess skin moisture in diaper zones and neck folds, keeping delicate infant skin pleasantly cool, dry, and soft."
    },
    150: {
        'clean_name': "MamyPoko Pants All Night Absorb Diapers (Size L), 26 pcs",
        'keywords': "mamypoko pants, all night absorb, size l diaper, baby diaper pants, " + COMMODITY_KEYWORDS['baby_care'],
        'description': "Easy-to-wear pull-up baby diaper pants featuring criss-cross absorbent core. Absorbs up to 7 glasses of urine, preventing leakages and ensuring up to 12 hours of dry, restful sleep."
    },
    110: {
        'clean_name': "Nestlé Cerelac Wheat Apple Baby Cereal with Milk (Stage 1), 360 g",
        'keywords': "nestle cerelac, wheat apple cerelac, stage 1 baby cereal, infant food, baby khabar, " + COMMODITY_KEYWORDS['baby_care'],
        'description': "Iron-fortified complementary baby food designed for babies from 6 months onwards. Enriched with 14 vital nutrients, vitamins, and minerals to support healthy growth and cognitive development."
    },
}


class Command(BaseCommand):
    help = "Enriches product catalog with professional names, trilingual search keywords, and Blinkit-style descriptions"

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Persist changes to database (default is dry-run mode)'
        )
        parser.add_argument(
            '--backup',
            action='store_true',
            default=True,
            help='Take a JSON backup of catalog_product before making changes'
        )

    def handle(self, *args, **options):
        is_apply = options.get('apply', False)
        mode_str = "LIVE APPLY MODE (WRITING TO DB)" if is_apply else "DRY-RUN MODE (NO CHANGES WILL BE COMMITTED)"

        self.stdout.write(self.style.MIGRATE_HEADING("=" * 70))
        self.stdout.write(self.style.MIGRATE_HEADING(f"  EXIDASH CATALOG METADATA ENRICHMENT PIPELINE"))
        self.stdout.write(self.style.MIGRATE_HEADING(f"  Status: {mode_str}"))
        self.stdout.write(self.style.MIGRATE_HEADING("=" * 70))

        # 1. Backup if apply mode
        if is_apply and options.get('backup', True):
            self.stdout.write(">> Taking pre-flight JSON database snapshot...")
            all_prods = list(Product.objects.all().values())
            # Convert non-serializable types if any
            clean_prods = []
            for p in all_prods:
                p_copy = {}
                for k, v in p.items():
                    p_copy[k] = str(v) if not isinstance(v, (str, int, float, bool, list, dict, type(None))) else v
                clean_prods.append(p_copy)
            with open('media/catalog_backup_pre_enrichment.json', 'w') as f:
                json.dump(clean_prods, f, indent=2)
            self.stdout.write(self.style.SUCCESS(f"   [OK] Snapshot of {len(clean_prods)} products saved to media/catalog_backup_pre_enrichment.json"))

        # Fetch all parent products first
        parent_products = list(
            Product.objects.filter(parent_product__isnull=True)
            .select_related('category', 'brand')
            .order_by('id')
        )
        self.stdout.write(f">> Found {len(parent_products)} master/parent products.")

        updated_parents_count = 0
        updated_variants_count = 0

        with transaction.atomic():
            parent_metadata_cache = {}

            for p in parent_products:
                orig_name = p.name
                orig_keywords = p.search_keywords
                orig_desc = p.description

                # Look up specific override or fall back to rule-based generation
                specific = PRODUCT_SPECIFICS.get(p.id)

                if specific:
                    new_name = specific['clean_name']
                    new_keywords = specific['keywords']
                    new_desc = specific['description']
                else:
                    # Clean title: strip artificial 'BR ' prefix if unbranded or loose
                    new_name = orig_name
                    if new_name.startswith('BR '):
                        new_name = new_name[3:].strip()

                    # Enhance keywords: merge existing with commodity/brand tags
                    cat_name = (p.category.name if p.category else '').lower()
                    b_name = (p.brand.name if p.brand else '').lower()

                    # Determine base commodity keywords
                    matched_keys = []
                    for key_name, key_words in COMMODITY_KEYWORDS.items():
                        if key_name in cat_name or key_name in new_name.lower():
                            matched_keys.append(key_words)

                    base_addon = ", ".join(matched_keys) if matched_keys else ""
                    
                    # Merge unique keywords
                    existing_tokens = [t.strip().lower() for t in (orig_keywords or '').split(',') if t.strip()]
                    addon_tokens = [t.strip().lower() for t in base_addon.split(',') if t.strip()]
                    name_tokens = [t.strip().lower() for t in new_name.replace('/', ' ').replace(',', ' ').split() if len(t.strip()) > 2]
                    
                    combined_tokens = []
                    for tok in existing_tokens + name_tokens + addon_tokens:
                        if tok and tok not in combined_tokens:
                            combined_tokens.append(tok)

                    new_keywords = ", ".join(combined_tokens)
                    new_desc = orig_desc if orig_desc and len(orig_desc.strip()) > 30 else f"High quality {new_name}, freshly packed and sourced under stringent quality standards for everyday household use."

                # Cache clean parent state for variant cascading
                parent_metadata_cache[p.id] = {
                    'clean_name': new_name,
                    'keywords': new_keywords,
                    'description': new_desc,
                }

                # Check if changed
                if new_name != orig_name or new_keywords != orig_keywords or new_desc != orig_desc:
                    updated_parents_count += 1
                    if is_apply:
                        p.name = new_name
                        p.search_keywords = new_keywords
                        p.description = new_desc
                        p.save(update_fields=['name', 'search_keywords', 'description'])

            # 2. Process all child / variant products
            variants = list(
                Product.objects.filter(parent_product__isnull=False)
                .select_related('parent_product')
                .order_by('id')
            )
            self.stdout.write(f">> Cascading to {len(variants)} variant products...")

            for v in variants:
                p_id = v.parent_product_id
                parent_data = parent_metadata_cache.get(p_id)
                if not parent_data:
                    continue

                orig_v_name = v.name
                orig_v_keywords = v.search_keywords
                orig_v_desc = v.description

                # Determine clean weight string (e.g. 50g, 100g, 1kg, 6 pcs)
                net_q = str(v.net_quantity).rstrip('0').rstrip('.') if '.' in str(v.net_quantity) else str(v.net_quantity)
                if v.unit == 'pcs':
                    weight_label = f"{net_q} pc" if net_q == '1' else f"{net_q} pcs"
                else:
                    weight_label = f"{net_q}{v.unit}"

                # Check if variant name starts with 'BR '
                v_clean_title = orig_v_name
                if v_clean_title.startswith('BR '):
                    v_clean_title = v_clean_title[3:].strip()

                # Build standardized variant title
                # Remove trailing weight from parent name if present to avoid duplication
                parent_base = parent_data['clean_name']
                if ', ' in parent_base and any(u in parent_base.lower() for u in ['kg', 'g', 'ml', 'pcs', 'l']):
                    parent_base = parent_base.rsplit(', ', 1)[0].strip()

                # Construct clean variant title
                new_v_name = f"{parent_base} ({weight_label})"

                # Inherit parent keywords + append variant weight
                v_weight_tokens = f"{weight_label}, {net_q} {v.unit}"
                parent_kw = parent_data['keywords']
                if v_weight_tokens not in parent_kw:
                    new_v_keywords = f"{parent_kw}, {v_weight_tokens}"
                else:
                    new_v_keywords = parent_kw

                new_v_desc = parent_data['description']

                if new_v_name != orig_v_name or new_v_keywords != orig_v_keywords or new_v_desc != orig_v_desc:
                    updated_variants_count += 1
                    if is_apply:
                        v.name = new_v_name
                        v.search_keywords = new_v_keywords
                        v.description = new_v_desc
                        v.save(update_fields=['name', 'search_keywords', 'description'])

            if not is_apply:
                self.stdout.write(self.style.WARNING("\n[DRY RUN COMPLETE] Transaction rolled back safely."))
            else:
                self.stdout.write(self.style.SUCCESS("\n[SUCCESS] Transaction committed successfully to database!"))

        # Output Summary
        self.stdout.write("=" * 70)
        self.stdout.write(self.style.SUCCESS(f"  Enrichment Summary:"))
        self.stdout.write(f"  - Parent / Standalone Products Processed: {len(parent_products)}")
        self.stdout.write(f"  - Parent Products Updated:               {updated_parents_count}")
        self.stdout.write(f"  - Variant Products Processed:            {len(variants)}")
        self.stdout.write(f"  - Variant Products Updated:              {updated_variants_count}")
        self.stdout.write(f"  - Total Products Enriched:               {updated_parents_count + updated_variants_count} / {len(parent_products) + len(variants)}")
        self.stdout.write("=" * 70)

        # Validation Check
        empty_kw = Product.objects.filter(search_keywords='').count() + Product.objects.filter(search_keywords__isnull=True).count()
        empty_desc = Product.objects.filter(description='').count() + Product.objects.filter(description__isnull=True).count()
        self.stdout.write(f"  - Post-Execution Empty Keywords Count:   {empty_kw}")
        self.stdout.write(f"  - Post-Execution Empty Descriptions:     {empty_desc}")
        self.stdout.write("=" * 70)
