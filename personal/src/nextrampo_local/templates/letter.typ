// Plain cover letter: A4, single column, real text. All user text arrives as
// JSON data via `sys.inputs.data` and is placed as plain text (never evaluated).
#let data = json(bytes(sys.inputs.data))

#set document(
  title: if data.name != "" { data.name } else { none },
  author: data.authors,
  date: none,
)
#set page(paper: "a4", margin: (x: 2.2cm, y: 2cm))
#set text(
  font: "Libertinus Serif",
  size: 11pt,
  lang: data.lang,
  hyphenate: false,
  ligatures: false,
)
#set par(justify: false, leading: 0.65em, spacing: 1.1em)

#show title: set text(size: 18pt, weight: "bold")
#show title: set block(below: 0.6em)

#if data.name != "" { title(data.name) }
#if data.contact != "" { par(data.contact) }
#v(1.2em)
#if data.date != "" { par(data.date) }
#if data.recipient.len() > 0 {
  par({
    for (i, line) in data.recipient.enumerate() {
      if i > 0 { linebreak() }
      line
    }
  })
}
#if data.greeting != "" { par(data.greeting) }
#for p in data.paragraphs { par(p) }
#if data.closing != "" or data.name != "" {
  v(0.6em)
  par({
    data.closing
    if data.closing != "" and data.name != "" { linebreak() }
    data.name
  })
}
