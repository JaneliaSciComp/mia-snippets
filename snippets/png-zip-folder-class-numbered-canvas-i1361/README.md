# png-zip-folder-class-numbered-canvas-i1361

**A label only.** The class of each picture, as a label over PNG pictures that are members of a zip, one folder
per class, on the canvas planes of `png-zip-canvas-glob-i333`: plane k holds the id of picture k's class on the
pixels picture k occupies and 0 on the fill around them, `zyx` `uint16`. The raw is bound with
`png-zip-canvas-glob-i333`, and this snippet takes the same url, `glob` and `canvas`.

It is for a zip that the other folder-class snippets cannot take (`csv-folder-class-png-zip-canvas-glob-i1095`,
`jpeg-png-zip-folder-class-glob-i945`), for two reasons:

- **More than 255 classes.** Those take the ids from the binding, a mapping of each folder name to an id from 1
  to 255. This one numbers the folders itself, up to 65,535 of them, and the binding states only how many there
  are.
- **More pictures than can be looked at at open.** Those read a PNG header per picture at open. The headers of
  the pictures are spread through every 1 MiB block of the zip, so that costs about the whole zip (the example:
  1000 headers of one folder cost 143.7 MB, and all 890,737 would cost the 56 GB). This one reads the zip's
  directory at open and a picture's header only when its plane is read.

## What it presents

- **URLs.** As `png-zip-canvas-glob-i333`: each URL names one zip that holds pictures, a plain `<zip url>` or
  `<outer zip url>::<inner zip member>` for a zip nested in another; an outer member glob
  (`<outer zip url>::*/images.zip`) is expanded with `io.expand`. Several zips are concatenated in url order, and
  a zip named twice raises.
- **The planes.** The members that `glob` matches (an `fnmatch` pattern over member names; `*` also crosses
  `/`), sorted by name as strings within a zip: the same members in the same order as the raw's, so plane k of
  the label is plane k of the raw. A picture of `h x w` occupies rows `(H - h) // 2` to `+ h` and columns
  `(W - w) // 2` to `+ w` of its plane, `[H, W]` being `canvas`, exactly where the raw puts its pixels. That
  rectangle holds the picture's class id; every other pixel is 0.
- **The class of a picture** is the name of the folder that holds it: the last folder of its path
  (`02-004/02-004-0000000000.png` is of class `02-004`, and `train/02-004/x.png` too). A matched member that lies
  in no folder raises.
- **The ids.** The distinct folder names of the matched pictures, over all the zips, sorted as strings (by code
  point: digits before letters, upper case before lower, `a-b` before `a_b`), are numbered from 1. 0 is never a
  class: it is the fill around a picture. The mapping is in the error of an open without `classes` (below), and
  the opened array carries it as `classes`, a dict of name to id. The ids depend on which folders the glob
  matches: two arrays bound with different globs (`train/*/*.png`, `test/*/*.png`) number alike only if they
  match the same folder names.
- **dtype** `uint16`, whatever the number of classes; more than 65,535 folder names raise.
- **Access** `plane`. Open reads each zip's directory and no picture. A read of plane k reads the first 29 bytes
  of picture k, its PNG signature and IHDR, for its height and width: a deflated member is inflated from its
  start, that far. Those bytes lie in the 1 MiB block of the zip that a read of plane k of the raw takes, so the
  label adds nothing to what the raw costs. A zip that `io.open` cannot read by range (a deflated inner zip) is
  staged whole with `io.fetch`, as the raw does. The sizes of the planes read are kept. No pixel is decoded,
  ever, and only the rows and columns asked for are made.
- **A picture larger than the canvas** raises when its plane is read, naming the file and its size, as the raw
  does; nothing is cropped. A member that is not a PNG raises there too.
- **Voxel size:** `None`, as the raw's.

## Choosing params

No param needs `harness describe`: the snippet says what the zip offers.

- `glob`: the glob of the paired raw. Left out, or matching nothing, the error lists the zip's folders with the
  number of files in each (the first 60).
- `canvas`: the canvas of the paired raw. This snippet measures nothing; without it open fails and says so.
- `classes`: the number of classes. Leave it out once: the error states the number and lists every id with its
  class and the number of its pictures (`1 = '02-004' (x1000), 2 = '02-008' (x1000), ...`, up to 3000). Put the
  number in the binding. It is there so that a changed zip, with a folder more or less, fails at open instead
  of giving the same ids to other classes.
- `count` (optional): the number of pictures the glob matches, the first number of the raw's shape, so that a
  changed zip fails at open instead of shifting z.

## Known limits

- The label says which class a picture is, not where anything is in it: every pixel of a picture has the
  picture's id. A crop that lies wholly on the fill has no id.
- The canvas is not checked at open, on this snippet or on a raw bound with a `canvas`: a picture that does not
  fit is found when its plane is read. In the example the canvas is the largest picture of one folder of 894
  (see below), and no file of the zip states the sizes of the others.
- A picture's header is read, its pixels are not: a member that starts as a PNG and is damaged further on gives
  a label plane here and an error on the raw. Its CRC is not checked by this snippet (29 bytes of it are read).
- `classes` and `count` pin the numbers of folders and pictures, not their names: a zip in which a folder was
  renamed so that the order changes, with the numbers unchanged, would renumber unnoticed.
- The class is the folder name and nothing else: a table that gives a picture another label (the example's
  `metadata.csv` writes `nachr antagonist` for the folder `nachr_antagonist`) is not read.
- Stored members, zips nested in a zip (stored and deflated), several zips, a canvas too small, a member that is
  no PNG and every error above were exercised on synthetic zips over a local range server, where every plane
  was compared with `png-zip-canvas-glob-i333`'s plane of the same zip (the label is nonzero exactly where the
  raw holds the picture); the example is one zip of deflated 8-bit grey PNGs at a plain URL.

## Example

`examples/kaggle-cytoimagenet-pretraining-weak-labels.yaml`: CytoImageNet (Kaggle `stanleyhua/cytoimagenet`,
version 8), one zip of 56,077,922,918 bytes behind a redirect from www.kaggle.com to storage.googleapis.com,
every member deflated: 890,737 8-bit grey PNGs in 894 class folders, `<class>/<class>-<binary index>.png`, 596
to 1000 pictures a folder (852 folders have 1000), and three tables at the top level (`metadata.csv`,
`metadata.ftr`, `datasets_info.csv`). The members lie in the zip in the order of their names. The raw is
`png-zip-canvas-glob-i333` with `glob: '*/*.png'` and `canvas: [2048, 2048]`, shape `(890737, 2048, 2048)`; the
label is this snippet with the same two params, `classes: 894` and `count: 890737`.

The zip's directory is 98.2 MB, which is what an open costs: 98,644,582 bytes fetched, once for the raw and the
label together, since both read it from the same blocks. Opening the label then takes about 6 s, the time to
read 890,740 directory entries.

Tested from www.kaggle.com (each request is redirected to storage.googleapis.com) by range requests. `harness
smoke` of the example: ok, raw and label both `[890737, 2048, 2048]`, 1,048,576 bytes fetched beside the
directory. Seven planes were then read through both snippets, the label first: z=0
(`02-004/02-004-0000000000.png`, 2048 x 2048, id 1), z=890736 (`zymosan/zymosan-1111100111.png`, 256 x 256, id
894), z=255094 (`estrogen_receptor_agonist/...-0000000000.png`, 131 x 156, id 257) and four pictures that were
not cropped, of four other source datasets (`hela/hela-0000011011.png`, 1024 x 1344, id 363;
`collecting_duct/collecting_duct-0000110011.png`, 32 x 32, id 175;
`nuclear_speckles/nuclear_speckles-0010001000.png`, 512 x 512, id 589;
`trophozoite/trophozoite-0110001101.png`, 199 x 97, id 843). On each the label holds the id of the picture's
folder on one rectangle, at rows `(2048 - h) // 2` and columns `(2048 - w) // 2`, the raw is 0 everywhere
outside that rectangle and its nonzero pixels span it (but for five dark columns at the left of the first), and
a sub-region read equals the same part of the whole plane. A label plane cost 1,048,576 bytes, the block of its
picture, and the raw's read of the same plane after it cost nothing more.

Kaggle limits the requests of one address: after about 40 requests in a few minutes every request was answered
429 (`retry-after` 5 to 15 s) for some 45 minutes. Each block read is one request to www.kaggle.com, the
directory 14 of them, so a job that reads many planes of this zip may wait there.

**The canvas is not measured over the whole zip.** `[2048, 2048]` is the largest height and width among the
1000 pictures of folder `02-004` (128 to 2048 pixels), and the size of the record's sample. `metadata.csv` has a
crop box for each picture that was cropped from its source image (`x_min`, `x_max`, `y_min`, `y_max`; the
largest among the 259,497 rows looked at is 1536 x 1536), but those cells are empty for the pictures that were
not cropped (`crop` False, `scaling` 1.0; 5,707 of those rows, from 25 of the source datasets), and these are the
largest pictures: `02-004/02-004-0000000000.png`, 2048 x 2048, is one. So no file of the zip states the largest
picture, and this snippet does not read the table. A picture larger than 2048 pixels, if there is one, raises
when its plane is read, on the raw and on the label, naming the file.

The 894 ids, each before its class (the folder name):

```
1 02-004, 2 02-008, 3 02-030, 4 104-001, 5 104-004, 6 104-007, 7 104-008, 8 104-009, 9 17c, 10 22_cgamp, 11
23_cgamp, 12 4-1bb, 13 5ppp_dsrna, 14 5ppp_dsrna_lyovec, 15 6ckine, 16 a1atd-ipsc_patient_1, 17 a549, 18
acamprosate, 19 acetazolamide, 20 acetohexamide, 21 acitretin, 22 actin, 23 actin_inhibitor, 24 active_sars-cov-2,
25 activin-a, 26 activin-b, 27 activin-c, 28 activin-riib, 29 adiponectin, 30 aggresome, 31 ajmaline, 32
akt_inhibitor, 33 alk-ltk_family_inhibitor, 34 allopregnanolone, 35 allopurinol, 36 aloxistatin, 37
alpha-adrenergic_receptor_agonist, 38 alpha-adrenergic_receptor_antagonist, 39 altretamine, 40 amantadine, 41
ambenonium, 42 amcinonide, 43 amoxapine, 44 amphiregulin, 45 ampk_activator, 46 anastrozole, 47 angiogenin, 48
angiopoietin-1, 49 angiopoietin-2, 50 angiopoietin-4, 51 angiotensin_converting_enzyme_inhibitor, 52 aniracetam,
53 aphidicolin, 54 apremilast, 55 april, 56 arbidol, 57 aripiprazole, 58 atf4_targeted, 59 atomoxetine, 60
atp-sensitive_potassium_channel_blocker, 61 atp50_targeted, 62 aurora_kinase_inhibitor, 63 avagacestat, 64
axitinib, 65 azathioprine, 66 azelastine, 67 aztreonam, 68 b-ecgf, 69 b7-2, 70 b7-h2, 71 b7-h3, 72 b7-h7, 73 baef,
74 bafilomycin_a1, 75 balf, 76 bapa, 77 bcetx, 78 bcl2l2_targeted, 79 bdnf, 80 bendroflumethiazide, 81
benzthiazide, 82 beta-adrenergic_receptor_agonist, 83 beta-adrenergic_receptor_antagonist, 84 betacellulin, 85
betamethasone, 86 bezafibrate, 87 biperiden, 88 blc, 89 bmp-10, 90 bmp-2, 91 bmp-3, 92 bmp-4, 93 bmp-5, 94 bmp-6,
95 bmp-7, 96 bmp-8, 97 bmp-9, 98 brd-k99216703, 99 brd4_targeted, 100 bromodomain_inhibitor, 101
brutons_tyrosine_kinase-tec_family_inhibitor, 102 btn-2a1, 103 c12_ie_dap, 104 c1s, 105 c3a, 106 c5a, 107
c_di_amp, 108 caimp_cl592, 109 calr-kdel, 110 camostat, 111 candidalysin, 112 cap-37, 113 carbamazepine, 114
carbonic_anhydrase_inhibitor, 115 carvedilol, 116 casein_kinase_1_inhibitor, 117 ccl-1, 118 ccl-4, 119 ccl14a, 120
ccl21, 121 ccl28, 122 ccl4l1, 123 ccnd1_targeted, 124 ccne1_targeted, 125 cco, 126 cd-48, 127 cd155, 128 cd28, 129
cd30-ligand, 130 cd31, 131 cd4, 132 cd55, 133 cd58, 134 cd70, 135 cd84, 136 cdbtx, 137 cdk2_targeted, 138
cdk4_targeted, 139 cdk_inhibitor, 140 ceacam-1, 141 cefaclor, 142 celecoxib, 143 cell_body, 144 cell_junctions,
145 cell_membrane, 146 centrosome, 147 cgb, 148 checkpoint_kinase_inhibitor, 149 chek2_targeted, 150 chemerin, 151
chlorogenic_acid, 152 chloroquine, 153 chlorothiazide, 154 chlorpropamide, 155 chlorthalidone, 156 chlorzoxazone,
157 chr2_targeted, 158 cilnidipine, 159 cilostazol, 160 cimetidine, 161 cinnarizine, 162 cinoxacin, 163
ciprofibrate, 164 cladribine, 165 clarithromycin, 166 clc, 167 clofarabine, 168 clofibrate, 169 clomipramine, 170
clopamide, 171 clozapine, 172 cobicistat, 173 coco, 174 colchicine, 175 collecting_duct, 176 complement_c2, 177
cors26, 178 cortisone, 179 cox8a_targeted, 180 cpetx, 181 creg, 182 cripto-1, 183 crp, 184 cryptic, 185 ct-1, 186
ctak, 187 ctla-4, 188 ctrm_205, 189 cv-2, 190 cxc-x3, 191 cxcl16, 192 cyclooxygenase_inhibitor, 193
cytochrome_p450_inhibitor, 194 cytokinetic_bridge, 195 cytoplasmic_bodies, 196 dabrafenib, 197 danazol, 198 dapt,
199 darifenacin, 200 darunavir, 201 defb-3, 202 delcorine, 203 denguens1, 204 dexlansoprazole, 205
dextromethorphan, 206 diazoxide, 207 dienestrol, 208 difficult, 209 digoxin, 210 dihydroergocristine_mesylate, 211
dimethyl_fumarate, 212 dipivefrine, 213 dipyridamole, 214 disopyramide, 215 distal_convoluted_tubule, 216 dkk-1,
217 dkk-4, 218 dll-4, 219 dmc, 220 dmso, 221 dna-pk_inhibitor, 222 dna_alkylating_agent, 223
dna_synthesis_inhibitor, 224 domperidone, 225 dopamine_receptor_agonist, 226 dopamine_receptor_antagonist, 227
dot1l_targeted, 228 doxepin, 229 draxin, 230 droperidol, 231 dtx, 232 dydrogesterone, 233 e-selectin, 234 ebselen,
235 ecalectin, 236 ecltxiib, 237 eda, 238 efonidipine, 239 eg-vegf, 240 egfr_targeted, 241 ena-78, 242 endocan,
243 endoglin, 244 enoximone, 245 eotaxin-3-aa24-94, 246 eotaxin-3-aa27-94, 247 epirubicin, 248 epo, 249 er, 250
erbb3_targeted, 251 erbb_family_inhibitor, 252 ergic53, 253 es2, 254 esat6, 255 estradiol, 256 estramustine, 257
estrogen_receptor_agonist, 258 estrogen_receptor_antagonist, 259 estrone, 260 estropipate, 261 ethosuximide, 262
etodolac, 263 ezh2_targeted, 264 f-spondin, 265 faah_inhibitor, 266 fabp-2, 267 factor-d, 268 factor-h, 269
factor-x, 270 famotidine, 271 fas, 272 favipiravir, 273 fcgammariia, 274 fcgammariiib, 275 felbamate, 276
felodipine, 277 fenbufen, 278 fenofibrate, 279 fexofenadine, 280 fgf-10, 281 fgf-12, 282 fgf-16, 283 fgf-17, 284
fgf-18, 285 fgf-19, 286 fgf-20, 287 fgf-21, 288 fgf-22, 289 fgf-23, 290 fgf-4, 291 fgf-5, 292 fgf-6, 293 fgf-7,
294 fgf-8b, 295 fgf-8f, 296 fgf-9, 297 fgf-basic146, 298 fgfr_family_inhibitor, 299 fibroblast, 300 ficz, 301
fla_st, 302 flavoxate, 303 flrg, 304 flt-3-l, 305 flumazenil, 306 fluocinonide, 307 fluorometholone, 308
fluoxetine, 309 fluspirilene, 310 flutamide, 311 focal_adhesion_sites, 312 follistatin, 313 formoterol, 314
fractalkine, 315 fsl_1, 316 furosemide, 317 fusidic_acid, 318 g-csf-r, 319 gabapentin, 320 galectin-3, 321
galectin-4, 322 galectin-7, 323 galectin-8, 324 galt, 325 gamma_secretase_inhibitor, 326 gasp-2, 327 gcp-2, 328
gdf-1, 329 gdf-11, 330 gdf-15, 331 gdf-8, 332 gdf-9, 333 gdnf, 334 genistein, 335 gfbp-3, 336 gh, 337 gh-2, 338
gitrl, 339 glipizide, 340 gls_targeted, 341 glucocorticoid_receptor_agonist, 342
glycogen_synthase_kinase_3_inhibitor, 343 glycosylase_inhibitor, 344 glypican-3, 345 glypican-5, 346 gm-csf, 347
golgi, 348 gp130, 349 gro-alpha, 350 gro-b, 351 gro-gamma, 352 gs-441524, 353 gsk-3-beta, 354 guanfacine, 355
haloperidol, 356 hb-egf, 357 hbv_sag, 358 hcc-4, 359 hcc44, 360 hdac_inhibitor, 361 healthy, 362
heat_shock_protein_inhibitor, 363 hela, 364 hepg2, 365 hesperetin, 366 hesperidin, 367 hgf, 368
hgf_receptor_family_inhibitor, 369 hif_inhibitor, 370 histamine_receptor_antagonist, 371
histone_demethylase_inhibitor, 372 hiv_protease_inhibitor, 373 hkeb, 374 hklm, 375 hli_373, 376
hmg-coa_reductase_inhibitor, 377 hpsi0413i-coxy_33, 378 hpsi0513i-golb_2, 379 hpsi0613i-giuo_5, 380
hpsi0613i-vorx_2, 381 hpsi0813i-ffdm_3, 382 hpsi0913i-gedo_33, 383 hrce, 384 hsv_60_lyovec, 385 hsv_60_naked, 386
human, 387 huperzine_a, 388 huvec, 389 hvem, 390 hydrogen_potassium_atpase_inhibitor, 391
hydroxychloroquine_sulfate, 392 i-tac, 393 ibudilast, 394 ibuprofen, 395 icam-1, 396 idelalisib, 397 ie_dap, 398
ifn-alpha-a, 399 ifn-gamma, 400 ifn-omega, 401 ifnb-1, 402 ifne, 403 igf-i, 404 ikb_kinase_inhibitor, 405
il-1-alpha, 406 il-1-beta, 407 il-1-ra, 408 il-11, 409 il-12, 410 il-13, 411 il-15, 412 il-16, 413 il-17a, 414
il-17e, 415 il-17f, 416 il-18, 417 il-19, 418 il-2, 419 il-27, 420 il-28a, 421 il-29, 422 il-3, 423 il-33, 424
il-37b, 425 il-4, 426 il-5, 427 il-6, 428 il-6-r, 429 il-7, 430 il-9-r, 431 imiquimod, 432 indian-hedgehog, 433
indinavir, 434 indomethacin, 435 inha, 436 insr, 437 insulin-pro, 438 intermediate_filaments, 439 interphase, 440
ionotropic_gaba-a_receptor_positive_allosteric_modulator, 441 ip-10, 442 ipratropium, 443 iq_3, 444 irbesartan,
445 irisin, 446 isradipine, 447 ite, 448 iwp-2, 449 jagged-1, 450 janus_kinase_family_inhibitor, 451 jurkat, 452
ketoprofen, 453 kinase, 454 kinesin_inhibitor, 455 kininostatin, 456 kras_targeted, 457 kremen-2, 458 ku_60019,
459 kx2-391, 460 l_kynurenine, 461 lacz_targeted, 462 lamotrigine, 463 layilin, 464 lbp, 465 ldlr, 466
leflunomide, 467 lefty-long, 468 leptin-sr, 469 letrozole, 470 leukemia, 471 levobunolol, 472 levocabastine, 473
levodropropizine, 474 lhb, 475 lidocaine, 476 lif, 477 lisinopril, 478 lkn-1, 479 lman1_targeted, 480 lonidamine,
481 loperamide, 482 lopinavir, 483 loratadine, 484 losartan, 485 lps_ek, 486 lta1b2, 487 luc_targeted, 488
ly-294_002_hydrochloride, 489 lymphotactin, 490 lymphotoxin-a2, 491 lysine_methyltransferase_inhibitor, 492 m-csf,
493 m_tridap, 494 m_trilys, 495 machr_antagonist, 496 mag, 497 masitinib, 498 matrilin-2, 499 mcf_10a, 500
mcl1_targeted, 501 mcp-1, 502 mcp-2, 503 mcp-3, 504 mcp-4-, 505 md-1, 506 md-2, 507 mdc, 508 mdp, 509
mek_inhibitor, 510 melatonin, 511 meloxicam, 512 melphalan, 513 membrin, 514 metergoline, 515 methacholine, 516
methazolamide, 517 methdilazine, 518 methoxamine, 519 methylprednisolone, 520 metoclopramide, 521 metoprolol, 522
mexiletine, 523 microtubule_inhibitor, 524 microtubule_organizing_center, 525 microtubules, 526 midkine, 527
midodrine, 528 mif, 529 migalastat, 530 miglitol, 531 milrinone, 532 minocycline, 533 mip-1a, 534 mip-3a, 535
mip-3b, 536 mirtazapine, 537 mis, 538 mis12_targeted, 539 mitochondria, 540 mitotic_spindle, 541 mitoxantrone, 542
ml-9, 543 mmr, 544 molsidomine, 545 monoamine_oxidase_inhibitor, 546 msp, 547 mtor_inhibitor, 548 mtor_targeted,
549 mupirocin, 550 murabutide, 551 myc_targeted, 552 mycophenolic_acid, 553 n337250, 554 nabumetone, 555
nachr_agonist, 556 nachr_antagonist, 557 nap-2, 558 naproxen, 559 naratriptan, 560 nectin-2, 561 nematode, 562
netrin-1, 563 netrin-4, 564 neuralin-1, 565 neurturin, 566 nfkb_pathway_inhibitor, 567 ngf-beta, 568 ngf-r, 569
nicardipine, 570 nicergoline, 571 niclosamide, 572 nicotianamine, 573 nigericin, 574 nilutamide, 575 nimesulide,
576 nimodipine, 577 nitrendipine, 578 nkg5, 579 nmumg, 580 nodal, 581 non-selective_kinase_inhibitor, 582
norgestrel, 583 nrf2_activator, 584 nrg-1-b1, 585 nt-3, 586 nt-4, 587 nuclear_bodies, 588 nuclear_membrane, 589
nuclear_speckles, 590 nucleoli, 591 nucleoplasm, 592 nucleus, 593 odn2006, 594 ofloxacin, 595 olopatadine, 596
omeprazole, 597 ondansetron, 598 opg, 599 opioid_receptor_agonist, 600 orc4_targeted, 601 orlistat, 602
orphenadrine, 603 oseltamivir_carboxylate, 604 osm, 605 osteopontin, 606 ox40, 607 oxybuprocaine, 608
oxymetazoline, 609 oxymetholone, 610 p38_mapk_inhibitor, 611 pacritinib, 612 paexta, 613 pai-1, 614 paliperidone,
615 pam3csk4, 616 pancuronium, 617 par001, 618 par007, 619 parc, 620 pargyline, 621 paroxetine, 622 parthenolide,
623 pbef, 624 pcna, 625 pd_98_059, 626 pdgf, 627 pdgf-aa, 628 pdgfr_family_inhibitor, 629 penciclovir, 630
pentoxifylline, 631 pergolide, 632 peroxisome_proliferator-activated_receptor_activator, 633 perphenazine, 634
pgk-gfp_targeted, 635 pgn_ecndi_ultra_pure, 636 pgn_sandi_ultra_pure, 637 pharynx, 638 phenazopyridine, 639
phenformin, 640 phensuximide, 641 phentolamine, 642 phenytoin, 643 phloretin, 644 phloridzin, 645
phosphodiesterase_inhibitor, 646 phospholipase_inhibitor, 647 pi3k_inhibitor, 648 picotamide, 649 pik3ca_targeted,
650 pimecrolimus, 651 pimozide, 652 pinacidil, 653 pindolol, 654 pirfenidone, 655 piroxicam, 656 pkc_inhibitor,
657 placental-lactogen, 658 plgf-4, 659 podocyte, 660 podophyllotoxin, 661 polo-like_kinase_inhibitor, 662
polr2d_targeted, 663 poly_da_dt, 664 poly_da_dt_lyovec, 665 poly_ic_hmw, 666 poly_ic_lmw, 667 polydatin, 668
ppib_targeted, 669 pravastatin, 670 prazosin, 671 prdx1_targeted, 672 prednisolone, 673 prednisone, 674 pref-1,
675 primidone, 676 proegf, 677 progesterone_receptor_agonist, 678 propafenone, 679 prophase, 680 propranolol, 681
proximal_tubule_segments, 682 psma1_targeted, 683 ptdss1, 684 pts-1, 685 ptx, 686 q103860, 687 q111531, 688
q120368, 689 q24546, 690 quinestrol, 691 quinidine, 692 quinine, 693 quinine-ethyl-carbonate, 694 rab11, 695 rab5,
696 rab5_targeted, 697 rab5a, 698 rac1_targeted, 699 raf1_targeted, 700 raf_inhibitor, 701 ranolazine, 702
rantes-met, 703 red_blood_cell, 704 regorafenib, 705 relaxin-1, 706 repaglinide, 707 resistin, 708
respiratory_chain_inhibitor, 709 ret_rtk_inhibitor, 710 retinoic_acid_receptor_agonist, 711
rho_associated_kinase_inhibitor, 712 ribavirin, 713 rifampicin, 714 rifampin, 715 riluzole, 716 ring, 717
ritodrine, 718 ritonavir, 719 rna, 720 rna_synthesis_inhibitor, 721 roflumilast, 722 rosuvastatin, 723 rpe, 724
rspo-1, 725 rspo-2, 726 rspo-4, 727 rufinamide, 728 s10427, 729 s1174, 730 s12279, 731 s13580, 732 s14484, 733
s14729, 734 s15652, 735 s15788, 736 s18582, 737 s194768, 738 s1998, 739 s21749, 740 s24587, 741 s2947, 742 s35651,
743 s3887, 744 s4165, 745 s501295, 746 s501307, 747 s501309, 748 s501323, 749 s501339, 750 s501342, 751 s501351,
752 s501357, 753 s501392, 754 s502431, 755 s502432, 756 s5459, 757 s7128, 758 s8645, 759 salinomycin_sodium, 760
salmeterol, 761 sap, 762 scf, 763 scgf-alpha, 764 scopolamine_hydrobromide, 765 sdf-1, 766 sdf-1-beta, 767 sdf-1a,
768 serotonin_receptor_antagonist, 769 serpin-f1, 770 sfrp-2, 771 sfrp-3, 772 sfrp-4, 773 sfrp-5, 774
sfrs2_targeted, 775 shlamin_targeted, 776 shluc_targeted, 777 sibutramine, 778 siglec-1, 779 siglec-3, 780
siglec-5, 781 siglec-6, 782 siglec-7, 783 siglec-8, 784 siglec-9, 785 sigma_receptor_agonist, 786 simvastatin, 787
sir2-like_deacetylase_family_inhibitor, 788 sirolimus, 789 sirp-alpha, 790 sodium_4-phenylbutyrate, 791 soggy-1,
792 solithromycin, 793 sonic-hedgehog, 794 sparfloxacin, 795 ssrna40, 796 stabilin-2, 797 stat3_targeted, 798
storm-severe, 799 strong_inhibition_of_secretion, 800 stx2, 801 sulfaphenazole, 802 sulindac, 803 suz12_targeted,
804 tacrine, 805 tafa-1, 806 tafa-2, 807 tafa-3, 808 tafa-4, 809 tafa-5, 810 tamoxifen, 811 tamsulosin, 812
tankyrase_inhibitor, 813 tarc, 814 taxol, 815 tcdiffa, 816 tcdiffb, 817 teck, 818 telotristat, 819 tenofovir, 820
tent, 821 tetrabenazine, 822 tetrahydrozoline, 823 tgf-alpha, 824 tgf-b2, 825 tgf-b3, 826 theophylline, 827
thick_ascending_limb, 828 thiocolchicoside, 829 thioguanine, 830 thymoquinone, 831 timolol, 832 tl-1a, 833 tlr-4,
834 tnf-alpha, 835 tnf-beta, 836 tolazamide, 837 topoisomerase_inhibitor, 838 tpo, 839 trail, 840 tranilast, 841
trapidil, 842 trkc, 843 trophozoite, 844 tropisetron, 845 tsh-beta, 846 tweak, 847 tws_119, 848 twsg1, 849
txn_targeted, 850 u0126, 851 u2os, 852 ubiquitin_e3_ligase_inhibitor, 853 urokinase-r, 854
uv_inactivated_sars-cov-2, 855 valganciclovir, 856 valsartan, 857 vamp5, 858 vamp5_targeted, 859 vcam-1, 860
vczotx, 861 vegf-165, 862 vegf-d, 863 vegfc, 864 vegfr_family_inhibitor, 865 verapamil, 866 vero, 867 vesicles,
868 vinblastine_sulfate_salt, 869 vitronectin, 870 voglibose, 871 voltage-gated_calcium_channel_blocker, 872
voltage-gated_potassium_channel_blocker, 873 voltage-gated_sodium_channel_blocker, 874
wdr5-mll_interaction_inhibitor, 875 white_blood_cell, 876 wif-1, 877 wildtype, 878 wnt-10b, 879 wnt-16, 880
wnt-2b, 881 wnt-5a, 882 wnt-7a, 883 wortmannin_from_penicillium_funiculosum, 884 wpmy-1, 885 xbp_targeted, 886
xcl-2, 887 y-27632_dihydrochloride, 888 y6545, 889 yap1_targeted, 890 yeast, 891 yeinvasin, 892
yohimbine_hydrochloride, 893 zonisamide, 894 zymosan
```
