// ATS-friendly resume: A4, single column, real text, standard headings,
// no tables/columns/images/icons. All user text arrives as JSON data via
// `sys.inputs.data` and is placed as plain text (never evaluated as markup).
#let data = json(bytes(sys.inputs.data))

#set document(
  title: if data.name != "" { data.name } else { none },
  author: data.authors,
  date: none,
)
#set page(paper: "a4", margin: (x: 1.8cm, y: 1.6cm))
#set text(
  font: "Libertinus Serif",
  size: 10.5pt,
  lang: data.lang,
  hyphenate: false,
  ligatures: false,
)
#set par(justify: false, leading: 0.55em, spacing: 0.8em)
#set list(marker: [•], indent: 0.4em, body-indent: 0.5em, spacing: 0.45em)

#show title: set text(size: 20pt, weight: "bold")
#show title: set block(below: 0.6em)
#show heading: set block(above: 1.2em, below: 0.6em)
#show heading.where(level: 1): set text(size: 12.5pt, weight: "bold")
#show heading.where(level: 2): set text(size: 11pt, weight: "bold")
#show heading.where(level: 2): set block(above: 0.9em, below: 0.4em)

#let entry(e) = {
  if e.heading != "" { heading(level: 2, e.heading) }
  if e.meta != "" { block(above: 0.4em, below: 0.5em, text(style: "italic", e.meta)) }
  if e.bullets.len() > 0 { list(..e.bullets) }
}

#if data.name != "" { title(data.name) }
#if data.headline != "" { par(text(size: 12pt, data.headline)) }
#if data.contact != "" { par(data.contact) }

#for section in data.sections {
  heading(level: 1, section.title)
  if section.kind == "text" {
    for p in section.items { par(p) }
  } else if section.kind == "inline" {
    par(section.items.join(data.separator))
  } else if section.kind == "list" {
    list(..section.items)
  } else if section.kind == "entries" {
    for e in section.items { entry(e) }
  }
}
