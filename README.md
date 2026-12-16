# Katherine (Kat) Titterton — résumé & CV

[Résumé](https://kat-titter.github.io/kat-titter/resume.html) · [PDF](https://kat-titter.github.io/kat-titter/Katherine_Titterton_Resume.pdf) · [CV](https://kat-titter.github.io/kat-titter/cv.html) · [PDF](https://kat-titter.github.io/kat-titter/Katherine_Titterton_CV.pdf)

Edit `resume.html` and `cv.html`. GitHub Actions builds both PDFs, checks page counts, résumé layout, publication numbering and DOI links, and publishes only the contents of `_site` from main. Set the Pages publishing source to GitHub Actions before switching over.

## Local preview

Use Python 3.12 and the dependency versions in the workflow.

```sh
python3 -m pip install playwright==1.62.0 pypdf==6.21.4
python3 -m playwright install chromium
sh build.sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory _site
```

Visit /resume/, /cv/, /resume.pdf or /cv.pdf. The original HTML and PDF URLs also work. Set CHROME_BIN to use a local Chromium executable. The build replaces the generated _site directory. Keep source files outside it.

## History

Commit messages were reworded on 2026-12-06 to describe the changes only; the files at every commit are unchanged.
