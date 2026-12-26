use std::fs;
use wake_collector::coverage;

fn main() {
    let tsv = match fs::read_to_string("coverage/checklist.tsv") {
        Ok(t) => t,
        Err(e) => {
            eprintln!("cannot read coverage/checklist.tsv: {}", e);
            std::process::exit(2);
        }
    };
    let rows = match coverage::parse_tsv(&tsv) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("bad checklist.tsv: {}", e);
            std::process::exit(2);
        }
    };
    let md = coverage::render_markdown(&rows);
    if let Err(e) = fs::write("CHECKLIST.md", md.as_bytes()) {
        eprintln!("cannot write CHECKLIST.md: {}", e);
        std::process::exit(2);
    }
    println!("CHECKLIST.md written from coverage/checklist.tsv: {} rows", rows.len());
}
