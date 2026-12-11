Miku desktop companion character assets

Asset: miku-atlas.png
Canvas: 1536 x 1024 RGBA, six 512 x 512 cells.
Layout: first row idle / happy-wave / thinking; second row sleepy / walk-left / walk-right.
Metadata: atlas.json (x, y, width, height rectangles).
Creation: built-in image_gen tool, transparent_background=true.
Reference: user-provided Miku floral kimono design image.

Verified: full bodies and hair fit inside all six cells; same character costume and proportions; no labels or borders; actual alpha transparency. Alpha values range 0-254 (the generated format uses near-opaque 253-254 for character interiors). Outer atlas edges max alpha 1; between columns max alpha 2; between rows max alpha 5. Render with alpha blending, not black/white color-keying. Runtime can treat alpha <= 5 as transparent for hit-testing.

Prompt used:
Use case: stylized-concept.
Asset type: production 2D transparent sprite atlas for a Windows desktop companion.
Input image 1 is a character-design reference, not the layout to reproduce. Create the SAME adorable chibi Miku in the reference: very long flowing pastel turquoise twin tails, dark rectangular hair ornaments with pink accents, white flowers and green leaves at the sides, expressive golden-green eyes, delicate pastel mint-and-ivory floral kimono, flower obi, pale green ribbon sandals, short childlike chibi proportions. Match the soft clean anime linework and watercolor-like gentle shading.
Primary request: a precisely arranged 3 columns by 2 rows sprite sheet, SIX full-body isolated versions of this one character, each within its own equal rectangular cell, no overlap. Canvas landscape 1536x1024 if possible. Each cell 512x512; each character about 440 pixels tall, bottom of sandals aligned 30 pixels above bottom of its cell, centered horizontally, equal head/body size across cells. Keep all hair and sleeves comfortably inside cells and leave transparent gutters.
Reading order: top-left front-facing calm idle gentle smile arms relaxed; top-middle front-facing delighted smile waving one hand; top-right front-facing thinking with one hand near chin and curious eyes; bottom-left front-facing sleepy with eyes closed and slight head tilt, hands nestled together; bottom-middle left-facing profile taking a small walking step; bottom-right right-facing profile taking the opposite walking step. Full body head to sandals in all cells.
Background: real transparent alpha everywhere outside the six characters. No background wash, no white field, no checkerboard illustration, no platform, no shadow or ground, no cell borders, no written labels, no captions, no text, no watermarks. Preserve opaque pale clothing details and pastel hair highlights. Optimize clean silhouettes and readable faces at 260 px display height.
