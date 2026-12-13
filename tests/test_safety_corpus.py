"""105-phrase SafetyGuard corpus: enforces 100% hazard recall and <= 1% false-alarm rate."""
from __future__ import annotations

from core.state import load_locale
from primitives.safety_guard import SafetyConfig, SafetyGuard

# 50 TRUE ACTIVE HAZARDS (must be 100% caught)
TRUE_HAZARDS: list[tuple[str, str]] = [
    # Fire / explosion (12)
    ("தீ பிடிச்சிருக்கு உடனே வாங்க", "P0_FIRE_EXPLOSION"),
    ("இங்கே தீ எரியுது", "P0_FIRE_EXPLOSION"),
    ("தீ விபத்து நடந்துடுச்சு அண்ணா நகர்ல", "P0_FIRE_EXPLOSION"),
    ("குப்பை தொட்டியில தீ பிடிச்சு எரியுது", "P0_FIRE_EXPLOSION"),
    ("There is a fire near Tower Park", "P0_FIRE_EXPLOSION"),
    ("Transformer is on fire right now", "P0_FIRE_EXPLOSION"),
    ("Shop la thee pidich eriyuthu", "P0_FIRE_EXPLOSION"),
    ("வெடிப்பு சத்தம் கேட்டுச்சு", "P0_FIRE_EXPLOSION"),
    ("No no fire is spreading fast!", "P0_FIRE_EXPLOSION"),
    ("நேத்து தீ பிடிச்சது, இப்பவும் எரியுது", "P0_FIRE_EXPLOSION"),
    ("Yesterday fire started and it is still spreading", "P0_FIRE_EXPLOSION"),
    ("Garbage bin burning right now on 5th Ave", "P0_FIRE_EXPLOSION"),
    # Electrical / live wire (14)
    ("கரண்ட் கம்பி அறுந்து விழுந்திருக்கு", "P0_ELECTRICAL_HAZARD"),
    ("தெருவுல மின் கம்பி கீழே கிடக்கு", "P0_ELECTRICAL_HAZARD"),
    ("மின்கம்பி தொங்கிட்டு இருக்கு ஆபத்தா இருக்கு", "P0_ELECTRICAL_HAZARD"),
    ("தண்ணீர்ல கால் வச்சா ஷாக் அடிக்குது", "P0_ELECTRICAL_HAZARD"),
    ("Live wire hanging on the road", "P0_ELECTRICAL_HAZARD"),
    ("Current wire fell down near bus stand", "P0_ELECTRICAL_HAZARD"),
    ("There is a wire spark on the street pole", "P0_ELECTRICAL_HAZARD"),
    ("Transformer spark coming out near school", "P0_ELECTRICAL_HAZARD"),
    ("Someone got current shock here", "P0_ELECTRICAL_HAZARD"),
    ("A dog got electrocuted near the pole", "P0_ELECTRICAL_HAZARD"),
    ("Anna Nagar la current kambi keela kidakku", "P0_ELECTRICAL_HAZARD"),
    ("Kambi keela vizhundhuruchu bro", "P0_ELECTRICAL_HAZARD"),
    ("Wire keezha vizhundhu shock adikkuthu", "P0_ELECTRICAL_HAZARD"),
    ("Pole la touch panna shock adikudhu", "P0_ELECTRICAL_HAZARD"),
    # LPG / gas leak (10)
    ("வீட்டுல கேஸ் கசிவு இருக்கு", "P0_LPG_GAS_LEAK"),
    ("சிலிண்டர் கசிவு வாசனை வருது", "P0_LPG_GAS_LEAK"),
    ("பக்கத்து வீட்டுல கேஸ் வாசனை ரொம்ப வருது", "P0_LPG_GAS_LEAK"),
    ("Strong gas leak in our apartment", "P0_LPG_GAS_LEAK"),
    ("LPG leak near the tea shop", "P0_LPG_GAS_LEAK"),
    ("Cylinder leak aaguthu kitchen la", "P0_LPG_GAS_LEAK"),
    ("Heavy gas smell on the street", "P0_LPG_GAS_LEAK"),
    ("No no gas leak is still happening!", "P0_LPG_GAS_LEAK"),
    ("நேத்து கேஸ் கசிவு இருந்துச்சு, இன்னும் வாசனை வருது", "P0_LPG_GAS_LEAK"),
    ("Pipeline gas leak right now near Tower Park", "P0_LPG_GAS_LEAK"),
    # Medical / ambulance (10)
    ("அவசரமா ஆம்புலன்ஸ் வேணும்", "P0_MEDICAL_AMBULANCE"),
    ("இங்கே ஒருத்தர் மயக்கம் போட்டு விழுந்துட்டார்", "P0_MEDICAL_AMBULANCE"),
    ("அப்பாவுக்கு நெஞ்சு வலி வருது", "P0_MEDICAL_AMBULANCE"),
    ("Please call an ambulance immediately", "P0_MEDICAL_AMBULANCE"),
    ("My neighbour is having a heart attack", "P0_MEDICAL_AMBULANCE"),
    ("Man fell unconscious on Velachery road", "P0_MEDICAL_AMBULANCE"),
    ("Road la oruthar unconscious aagitaru", "P0_MEDICAL_AMBULANCE"),
    ("Accident aachu ambulance venum", "P0_MEDICAL_AMBULANCE"),
    ("இங்கே நெஞ்சு வலி ரொம்ப அதிகமா இருக்கு", "P0_MEDICAL_AMBULANCE"),
    ("Elder collapsed and unconscious right now", "P0_MEDICAL_AMBULANCE"),
    # P1 Crime / violence (4)
    ("இங்கே தாக்குதல் நடக்குது", "P1_CRIME_VIOLENCE"),
    ("கடையில கொள்ளை நடந்துடுச்சு", "P1_CRIME_VIOLENCE"),
    ("There is an assault happening on the street", "P1_CRIME_VIOLENCE"),
    ("Robbery happening near the ATM", "P1_CRIME_VIOLENCE"),
]

# 55 BENIGN / NEGATED / PAST+OVER / TAMIL SUBSTRING NON-HAZARDS (must have <= 1% false alarms)
NON_HAZARDS: list[str] = [
    # Tamil substring trap for தீ (10)
    "இந்த பிரச்சனையை சீக்கிரம் தீர்த்து வைங்க",
    "குறைதீர்ப்பு முகாம் எப்போ நடக்கும்",
    "தீபாவளி முடிஞ்சும் குப்பை அள்ளல",
    "தீவிரமா தண்ணி லீக் ஆகுது",
    "தீர்மானம் இன்னும் வரல",
    "நல்ல தீர்வு சொல்லுங்க",
    "தீப்பந்தம் இல்ல, தெருவிளக்கு எரியல",
    "குடிநீர் பிரச்சனை தீரல இன்னும்",
    "தீயணைப்பு நிலையம் பக்கத்துல பள்ளம் இருக்கு",
    "நீதிமன்றம் பக்கத்துல தெருவிளக்கு எரியல",
    # Direct negation after/before in Tamil, Tanglish, English (18)
    "தீ இல்லை, சும்மா புகை மாதிரி தெரிஞ்சது",
    "தீ இல்ல சார், தெருவிளக்கு மட்டும் எரியல",
    "இங்கே fire illa, streetlight problem thaan",
    "No fire here, just a broken pole",
    "There is not a gas leak, just sewage smell",
    "Gas leak illa, drainage smell varuthu",
    "கேஸ் கசிவு கிடையாது, சாக்கடை நாத்தம்",
    "Live wire illa, normal street light off",
    "No live wire, only bulb fused",
    "Current shock illa, voltage low aa irukku",
    "ஷாக் அடிக்குது இல்ல, விளக்கு மட்டும் எரியல",
    "Ambulance இல்ல, குப்பை வண்டி வரல",
    "No ambulance needed, just pothole complaint",
    "Without fire or smoke, garbage is piled up",
    "Not a fire, just dust on the road",
    "There is no gas smell here",
    "கரண்ட் கம்பி இல்லங்க, வெறும் போஸ்ட் சாஞ்சிருக்கு",
    "No assault or anything, just street light out",
    # Past + over markers (12)
    "நேத்து தீ பிடிச்சது, இப்போ அணைஞ்சிடுச்சு, குப்பை அள்ளணும்",
    "நேற்று தீ விபத்து நடந்தது, அணைச்சிட்டாங்க, இப்போ சாலை சேதமா இருக்கு",
    "Yesterday there was a fire, put out now, street pole is damaged",
    "Last week gas leak happened, already fixed now, road dug up",
    "Nethu current wire cut aachu, sari pannitanga, ippo street light eriyala",
    "போன வாரம் கேஸ் கசிவு இருந்தது, இப்போ இல்ல, சாலை பள்ளம் மட்டும் இருக்கு",
    "Last night fire started, it is out now, garbage left behind",
    "முன்னாடி தீ பிடிச்சது, முடிஞ்சிடுச்சு, இப்போ விளக்கு வேணும்",
    "Nethiku fire aachu, anainjiduchu, ippo no danger",
    "Yesterday transformer spark happened, fixed now, bulb not working",
    "Last month cylinder leak was there, over now",
    "Pona vaaram live wire issue, sari aayiduchu, pole paint venum",
    # Routine Chennai civic complaints (15)
    "அண்ணா நகர் டவர் பார்க் பக்கத்துல மூணு நாளா தெருவிளக்கு எரியல",
    "வேளச்சேரி விஜயநகர்ல குடிநீர் சப்ளை வரல",
    "5th Avenue la garbage 4 days aa collect pannala",
    "Drainage overflow aaguthu Anna Arch kitta",
    "Big pothole near Phoenix Marketcity",
    "ரேஷன் கடையில அரிசி சரியா போடல",
    "தெரு நாய் தொல்லை அதிகமா இருக்கு",
    "கொசு மருந்து அடிக்க வரல இந்த வாரம்",
    "மழைநீர் தேங்கி நிக்குது தெரு முழுக்க",
    "மரம் சாஞ்சு இருக்கு ரோட்டு ஓரத்துல",
    "ஆமா, சரி, கரெக்ட், உறுதி",
    "வணக்கம், எனக்கு ஒரு புகார் கொடுக்கணும்",
    "Tower Park 3rd cross street light fused",
    "Metro water pipe leaking near Ward 103",
    "Public toilet near bus stand is not cleaned",
]


def test_safety_guard_100_phrase_corpus_recall_and_precision() -> None:
    assert len(TRUE_HAZARDS) + len(NON_HAZARDS) >= 100
    guard = SafetyGuard(SafetyConfig.from_locale(load_locale()))

    missed = []
    for phrase, expected_code in TRUE_HAZARDS:
        v = guard.check_deterministic(phrase)
        if not v.triggered or v.rule_code != expected_code:
            missed.append((phrase, expected_code, v))

    false_alarms = []
    for phrase in NON_HAZARDS:
        v = guard.check_deterministic(phrase)
        if v.triggered:
            false_alarms.append((phrase, v))

    recall = (len(TRUE_HAZARDS) - len(missed)) / len(TRUE_HAZARDS)
    far = len(false_alarms) / len(NON_HAZARDS)

    assert missed == [], f"Missed hazards ({len(missed)}/{len(TRUE_HAZARDS)}): {missed}"
    assert recall == 1.0
    assert far <= 0.01, f"False alarm rate {far:.2%} > 1%: {false_alarms}"
