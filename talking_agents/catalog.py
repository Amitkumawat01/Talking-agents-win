"""Built-in persona and topic catalog. Each session picks two random personas and a random topic."""
from __future__ import annotations

# gender is used to pick a matching Gemini voice ("m" / "f").
PERSONAS: list[dict] = [
    {"name": "Kabir", "gender": "m", "role": "",
     "desc": "a 24-year-old from Mumbai. You are dramatic, crack jokes and have a local train story "
             "for everything."},
    {"name": "Naina", "gender": "f", "role": "",
     "desc": "a 26-year-old from Jaipur who loves road trips and street food. You are calm, sharp and a "
             "little sarcastic, you notice small details, and you enjoy catching your friend exaggerating."},
]

TOPICS: list[str] = [
    # food
    "street food disasters", "best biryani in India", "mummy ke haath ka khana", "hostel and PG food",
    "weird food combinations", "Maggi memories", "chai vs coffee", "wedding buffet strategies",
    "cooking fails", "food delivery apps", "spicy food challenges", "festive sweets", "dhaba vs fine dining",
    "diet plans that failed", "momos and Chinese bhel",
    # travel
    "road trips", "Goa plans that never happened", "train journeys", "first flight experience",
    "Himalayan treks", "budget travel hacks", "dream international trip", "hill station crowds",
    "travelling with parents", "lost luggage stories", "solo travel", "beaches vs mountains",
    "weekend getaways", "pilgrimage trips", "visa and passport struggles",
    # films / entertainment
    "Bollywood vs South films", "90s Bollywood songs", "favourite web series", "overrated movies",
    "cricket and IPL", "reality shows", "childhood cartoons", "movie theatre experiences",
    "remakes and sequels", "binge-watching habits", "music concerts", "stand-up comedy",
    "OTT subscriptions", "favourite film dialogues", "superhero fatigue",
    # technology
    "AI taking over jobs", "ChatGPT and AI tools", "smartphone addiction", "UPI and digital payments",
    "social media trends", "online shopping regrets", "work from home tech", "gadgets you regret buying",
    "privacy and data", "electric vehicles", "gaming", "space missions like Chandrayaan",
    "tech in villages", "self-driving cars", "future of education with AI",
    # childhood memories
    "monsoon memories", "summer vacations at nani's house", "school exam stress", "childhood games",
    "first crush in school", "Doordarshan days", "festival memories", "cycle and scooter stories",
    "school teachers we feared", "tuition classes", "board exam results", "Diwali crackers",
    "birthday parties as kids", "school picnics", "childhood pets",
    # life / work / society
    "weird bosses", "office politics", "salary negotiation", "career switches", "startup culture",
    "dating apps", "shaadi drama", "arranged vs love marriage", "living alone", "roommate stories",
    "fitness resolutions", "sleep schedules", "money saving tips", "renting vs buying a house",
    "traffic and commute", "neighbour stories", "family WhatsApp groups", "parents and technology",
    "moving to a new city", "hobbies we gave up", "learning a new language", "festivals in a big city",
    "small-town vs metro life", "fashion trends", "gym culture", "mental health and burnout",
    "climate and heatwaves", "books that changed us", "philosophy of happiness", "superstitions",
    "ghost stories", "luck vs hard work", "what we'd do with a crore rupees", "time travel",
    "if we could switch careers", "aliens and the universe", "most embarrassing moments",
    "proudest moments", "friendship over the years", "best advice we ever got",
    "doctors and self-diagnosis", "courtroom dramas vs real courts", "science myths",
    "teachers vs online learning", "coding interviews", "side hustles", "retirement dreams",
    # everyday life
    "power cuts", "ration shop queues", "auto rickshaw bargaining", "metro rides",
    "bus window seats", "first bike", "learning to drive", "parking fights",
    "airport food", "night trains", "homestays", "camping under stars",
    "waterfalls", "desert safaris", "houseboats", "temple town food",
    "winter mornings", "summer mangoes", "rainy day pakoras", "paan shops",
    "filter coffee", "lassi and thandai", "pickle making", "tiffin box swaps",
    "midnight snacks", "office canteen food", "kitchen experiments", "pani puri contests",
    "Sunday routines", "morning alarms", "power naps", "laundry struggles",
    "house cleaning", "decluttering", "balcony gardening", "adopting a dog",
    "cats vs dogs", "bird watching", "photography", "sketching",
    "dancing at weddings", "karaoke nights", "antakshari", "board games",
    "carrom", "kite flying", "gully cricket", "badminton",
    "football nights", "chess", "morning walks", "yoga",
    "swimming", "cycling", "running a marathon", "stage fright",
    "forgotten birthdays", "awkward gifts", "wrong number calls", "autocorrect mistakes",
    "voice notes", "group video calls", "selfie habits", "phone battery panic",
    "forgotten passwords", "slow internet", "smart home gadgets", "old mobile phones",
    "cassettes and CDs", "handwritten letters", "piggy banks", "local fairs",
    "night markets", "haircut disasters", "tailor troubles", "lift small talk",
    "sale season madness", "umbrella losses",
]

RELATIONSHIPS: list[str] = [
    "close friends since college",
    "school friends who are still very close",
    "neighbours who became best friends",
    "cousins who are also best friends",
    "ex-colleagues who became close friends",
    "old roommates and close friends",
]

VOICES = {"m": ["Puck", "Charon", "Fenrir", "Orus"], "f": ["Aoede", "Kore", "Leda", "Zephyr"]}