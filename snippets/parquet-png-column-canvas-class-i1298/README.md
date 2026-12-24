# parquet-png-column-canvas-class-i1298

Reads a column of PNG images **of differing height and width** from Apache Parquet tables, one row per z plane
on a canvas the binding gives; and, with `class_column`, **the class of each row** from a column of whole numbers
of the same tables, as a label on the same planes. This is how Hugging Face stores an image classification
dataset: an `Image` column (a struct of `bytes`, the PNG file, and `path`) and a `ClassLabel` column, in shards.

It exists because `parquet-png-column-krokicki-132` stacks rows of one size and raises on a row unlike row 0,
and `parquet-class-column-png-zip-glob-i946` paints a class column only on the grid of separate PNG files. No
Parquet library is on the allowlist, so the file is parsed here (footer, page headers, offset index, pages).

## What it returns

- **Raw** (no `class_column`): `zyx` for grey PNGs, `zcyx` for colour ones (c = the samples in file order),
  `uint8`, or `uint16` for 16-bit PNGs; `(rows, canvas height, canvas width)`. A row's image is unchanged in the
  **centre** of its plane, at row `(H - h) // 2` and column `(W - w) // 2`, with 0 around it. A 1-, 2- or 4-bit
  grey PNG is returned as its stored values, not the 0..255 the decoder stretches them to.
- **Label** (`class_column`): `zyx`, the row's number in that column **+ 1** over the height x width of the
  row's image, where the raw has it, and 0 on the fill. 0 stays "no image", so class number 0 is id 1. `uint8`
  up to 255 classes, `uint16` or `uint32` beyond; the number of classes is the number of names the footer states
  for the column (a Hugging Face `ClassLabel`), else the largest number in the urls + 1.
- **z** is the row of the tables, through the urls in their order, without the rows the size params leave out.
  Rows are not sorted. The planes are independent pictures: z is no depth, and a place on the canvas means
  nothing.
- **Access** `plane`: a row is one PNG, decoded whole. A read finds the row's data page (known from open),
  reads it and decodes the one PNG; the last page and the last decoded row are kept. A box that lies on the fill
  of its plane reads nothing, and a label read reads nothing at all.
- **Voxel size** `None`: the table states none.

## URLs

One or more Parquet files, plain urls (or `<dir url>/::<glob>` where the host has a directory index; the
Hugging Face Hub has none, so its shards are written out). Several files are taken in the order of the urls,
their rows one after another. Every file must have the columns.

## What open reads

The sizes are in the PNG headers and nowhere else: the footer's statistics give at most the smallest value of
the column, and the files here have no column index for it. So open reads **the header of every row**: every
data page of the image column of every url, adjacent pages together in reads of up to 32 MiB, nothing decoded.
That is the whole image column, which in a table of images is nearly the whole file (the example: 1.58 GB in
214 range requests, about 17 s), counted against the job's byte cap. The pass is kept for the process, so the
arrays of one binding (a raw and its label, the size classes of one table) make it once, and `io` caches the
blocks. In return open knows which rows fit: a row that does not fit, a null row, a row that is not a PNG and
rows of two kinds fail at open, not at crop or stage. A label also reads its class column, whole (small).

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); none needs
`harness describe`.

- `column`: bind without it once. The error lists the table's rows and columns by what they can be:
  `The table has 10000 rows; its columns of binary values (params.column: one could hold image files): 'image';
  its columns of whole numbers (params.class_column: one could hold each row's class): 'label' (int64, a Hugging
  Face ClassLabel of 155 names); its other columns: image.path (string), ifcb_roi_pid (string), classname
  (string)`. The record says which binary column is the image. A label takes its raw's `column`.
- `canvas`: bind without it once. The error states the sizes: `the 97026 images are 20 to 1034 pixels high and
  40 to 1378 wide (height x width; 297 fit 64x64, 18036 fit 128x128, 69918 fit 256x256, 89918 fit 512x512, 96375
  fit 1024x1024, 97026 fit 2048x2048); the tallest is row 3565 of column 'image' of .../train-00004.parquet
  (1034x785), the widest row 3299 ... (795x1378); the smallest canvas that holds them all is canvas: [1034,
  1378]`. A canvas smaller than the largest image gives the same statement and names one row that does not fit.
  - Where that canvas holds every image without most of every plane being fill, give it.
  - Where a few images are far larger than the rest, it makes every other plane almost entirely fill, and most
    crops drawn on it are empty and fail the harness's content filter. Bind **size classes** instead: one array
    with `canvas: [128, 128], skip_larger: true`, the next with `canvas: [256, 256], skip_fitting: [128, 128],
    skip_larger: true`, and so on, each class leaving out what the class before it holds. For the last class
    leave out `canvas` once more: with `skip_fitting` the error states the sizes of the rows that are left and
    the smallest canvas that holds them. An array whose canvas is no larger than the crop size is cropped
    whole, one image per crop.
- `skip_larger`, `skip_fitting`: as above. Say in the binding which array holds the rows one leaves out.
- `class_column`: on a label only, with its raw's urls, `column`, `canvas`, `skip_larger`, `skip_fitting` and
  `count`, so that both hold the same rows. It is one of the columns of whole numbers the error above lists.
  A column of text (`classname`) is not taken: text gives no order of ids. A name that is not such a column
  raises with the same list and, for a `ClassLabel`, every id with its name (`The class ids of 'label' (its
  number + 1): 1 'Acanthoica_quattrospina', 2 'Akashiwo', ...`): that is where the ids' names are read.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed table fails at open
  instead of shifting z.

## What the fill means

- The 0 around an image is not data. An image may hold 0 too, so the fill cannot be told from data by its
  value; an image's extent on its plane follows from its height and width only, and the label is nonzero on
  exactly that rectangle.
- The harness draws crops anywhere on the canvas. A crop shows an image, or a part of it, with the fill around
  it, and its intensity stretch includes the fill. A crop that lies entirely on fill is constant and the
  harness's content filter drops it, as it drops one whose image covers less than 5% of it.
- `harness crop` draws an array in proportion to its crop positions, and a plane no larger than the crop has
  one. With size classes, nearly all crops therefore come from the arrays with the largest canvases.
- The class is of the whole picture: the label is a rectangle of one id, not an outline of what is shown.

## Parquet variants read

Data pages V1 and V2; PLAIN values and dictionary-encoded ones (`PLAIN_DICTIONARY`, `RLE_DICTIONARY`, with their
dictionary page); pages uncompressed or compressed with snappy, gzip, brotli, zstd or lz4_raw; optional and
required columns, at any nesting of structs; int32 and int64 class columns; several row groups; files with and
without an offset index (without one the page headers are walked). A server that does not serve ranges is
fetched whole.

## Known limits

- PNG only: a row of another format raises at open, naming the row and its first bytes. Palette PNGs are refused
  at open, PNGs with a tRNS chunk when they are read. All rows of an array must be of one colour type and bit
  depth.
- Every open costs the image column of every url (above). There is no cheaper way to a row's size.
- A null image, a null class, a negative class number (`-1`, Hugging Face's "no label") and a number the footer
  names no class for raise at open; nothing is skipped but by size.
- Class ids are the column's numbers + 1, whatever they mean; a class column of text is not read. The names
  are taken from the footer's `huggingface` metadata only to count the classes and to list them in an error.
- A read costs the row's whole data page. Not read, each refused with an error that names it: the encodings
  `DELTA_*` and `BYTE_STREAM_SPLIT`, lzo and Hadoop-framed lz4, list columns, encrypted files, column chunks in
  another file. Page CRCs are not checked.
- Where two arrays of one process read different states of one url, each state is measured by itself (the pass
  is kept under the footer's bytes).

## Example

`examples/hf-sosiklab-nes-plankton-ifcb-2022.yaml`: NES plankton IFCB classifier 2022 training data, ten
Parquet shards on the Hugging Face Hub (`train-00000` to `train-00007`, `validation-00000`, `validation-00001`;
1,576,381,365 bytes, written by parquet-cpp-arrow 23.0.1), 97,026 rows: `image` (uncompressed PLAIN pages with an
offset index, one to three row groups a file), `label` (int64, snappy, dictionary), `ifcb_roi_pid`, `classname`.
All images are 8-bit grey PNGs, 20x40 to 1034x785 and 795x1378 (height x width), in 11,862 different sizes.

Four size classes, each a raw and its label (`class_column: label`, ids 1 to 155, `uint8`):

| raw | params | planes | shape |
|---|---|---|---|
| 0 | `canvas: [128, 128], skip_larger: true` | 18,036 | (18036, 128, 128) |
| 1 | `canvas: [256, 256], skip_fitting: [128, 128], skip_larger: true` | 51,882 | (51882, 256, 256) |
| 2 | `canvas: [512, 512], skip_fitting: [256, 256], skip_larger: true` | 20,000 | (20000, 512, 512) |
| 3 | `canvas: [1034, 1378], skip_fitting: [512, 512]` | 7,108 | (7108, 1034, 1378) |

What was checked on the real files:

- 42 planes of each class (40 at random, the first and the last), read whole and as a random box, equal the
  PNG that `parquet-png-column-krokicki-132`'s reader (row by row through the offset index, another path than
  this snippet's pass) finds at the same row of the same shard, decoded and put in the centre of the canvas;
  the label of each of these planes is the row's `label` + 1 on exactly that rectangle and 0 elsewhere. z
  ranges with a step and single y indices equal slices of the whole planes.
- The rows of each class are those an independent pass over the PNG headers chooses, in table order.
- On all 97,026 rows the footer's name of the `label` number equals the row's `classname` (read with this
  snippet's page reader: snappy, a dictionary page, `RLE_DICTIONARY` pages with definition levels); all 155
  classes occur, and the ten footers state the same 155 names.
- `harness smoke`: ok, 1,576,344,309 bytes. `harness crop --n 4`: four crops (3 draws dropped by the content
  filter, 2 by overlap), all from raw 3, which has nearly all the crop positions.

The variants these files do not have were run on synthetic Parquet files written by hand for the test, through
a local stand-in for `io`: every combination of the six codecs, page V1/V2, PLAIN/dictionary, with/without
offset index and nested-optional/flat-required columns (96 files; int32 and int64 classes, levels and
dictionary indices run-length and bit-packed, one to three row groups, page headers longer than the first
read, files that must be fetched whole), every plane of raw and label compared; several files and size classes
over them; RGB (`zcyx`), 16-bit and 1-bit PNGs; and the refusals above.

The class ids of `label` (id = ClassLabel index + 1):

1 Acanthoica_quattrospina, 2 Akashiwo, 3 Alexandrium_catenella, 4 Amphidinium, 5 Amylax, 6 Apedinella, 7
Asterionellopsis_glacialis, 8 Bacillaria, 9 Bacillariophyceae, 10 Bacteriastrum, 11 Balanion, 12 Biddulphia, 13
Calciopappus, 14 Calciosolenia_brasiliensis, 15 Cerataulina_pelagica, 16 Tripos, 17 Tripos_furca, 18
Tripos_fusus, 19 Tripos_lineatus, 20 Chaetoceros, 21 Chaetoceros_danicus, 22 Chaetoceros_didymus, 23
Chaetoceros_didymus_TAG_external_flagellate, 24 Chaetoceros_peruvianis, 25 Chaetoceros_similis, 26
Chaetoceros_socialis, 27 Chaetoceros_subtilis, 28 Chaetoceros_tenuissimus, 29 Chaetoceros_throndsenii, 30
Prorocentrum_dentatum, 31 Chrysochromulina, 32 Chrysochromulina_lanceolata, 33 Copepod_nauplii, 34
Corethron_hystrix, 35 Corymbellus, 36 Coscinodiscus, 37 Cylindrotheca, 38 Cylindrotheca_morphotype1, 39
Dactyliosolen_blavyanus, 40 Dactyliosolen_fragilissimus, 41 Delphineis, 42 Dictyocha, 43 Dictyocysta, 44
Didinium, 45 Dinobryon, 46 Dinophyceae, 47 Dinophysis_acuminata, 48 Dinophysis_norvegica, 49 Dinophysis_tripos,
50 Ditylum_brightwellii, 51 Emiliania_huxleyi, 52 Ephemera, 53 Eucampia, 54 Eucampia_morphytype1, 55 Euglena, 56
Euplotes, 57 Euplotes_morphotype1, 58 Eutintinnus, 59 Favella, 60 Gonyaulax, 61 Guinardia_delicatula, 62
Guinardia_delicatula_TAG_internal_parasite, 63 Guinardia_flaccida, 64 Guinardia_striata, 65 Gyrodinium, 66
Hemiaulus, 67 Hemiaulus_membranaceus, 68 Heterocapsa_rotundata, 69 Kryptoperidinium_triquetrum, 70 Karenia, 71
Katodinium_or_Torodinium, 72 Laboea_strobila, 73 Lauderia_annulata, 74 Leegaardiella_ovalis, 75 Leptocylindrus,
76 Leptocylindrus_mediterraneus, 77 Licmophora, 78 Margalefidinium, 79 Mesodinium, 80 Nanoneis, 81 Odontella, 82
Ophiaster, 83 Oxytoxum, 84 Paralia_sulcata, 85 Parvicorbicula_socialis, 86 Phaeocystis, 87 Phaeocystis_debris,
88 Pleuronema, 89 Pleurosigma, 90 Polykrikos, 91 Prorocentrum, 92 Prorocentrum_micans, 93
Prorocentrum_triestinum, 94 Proterythropsis, 95 Protoperidinium, 96 Pseudo-nitzschia, 97
Pseudochattonella_farcimen, 98 Pyramimonas, 99 Pyramimonas_longicauda, 100 Pyramimonas_morphotype1, 101
Acantharia, 102 Rhabdolithes, 103 Rhizosolenia, 104 Scrippsiella, 105 Skeletonema, 106 Stenosemella_morphotype1,
107 Stenosemella_pacifica, 108 Stephanopyxis, 109 Pelagostrobilidium, 110 Strombidium_capitatum, 111
Strombidium_conicum, 112 Strombidium_inclinatum, 113 Strombidium_morphotype1, 114 Strombidium_morphotype2, 115
Strombidium_tintinnodes, 116 Strombidium_wulffi, 117 Syracosphaera_pulchra, 118 Thalassionema, 119
Thalassiosira, 120 Thalassiosira_TAG_external_detritus, 121 Thalassiosira_sp_aff_mala, 122 Tiarina_fusus, 123
Tintinnina, 124 Tintinnidium_mucicola, 125 Tintinnopsis, 126 Tontonia_appendiculariformis, 127
Paratontonia_gracillima, 128 Trichodesmium, 129 Vicicitus_globosus, 130 Warnowia, 131 Amoeba, 132 bead, 133
bubble, 134 camera_spot, 135 Ciliophora, 136 coccolithophorid, 137 Cryptophyta, 138 detritus, 139
detritus_transparent, 140 fecal_pellet, 141 fiber, 142 fiber_TAG_external_detritus, 143 flagellate, 144
flagellate_morphotype1, 145 flagellate_morphotype3, 146 nanoplankton_mix, 147 pennate, 148
pennate_Pseudo-nitzschia, 149 pennate_Thalassionema, 150 pennate_morphotype1, 151 pollen, 152 shellfish_larvae,
153 Bacillariophyceae_morphotype1, 154 unknown2, 155 zooplankton

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
