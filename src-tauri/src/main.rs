// Empêche l'ouverture d'une fenêtre console en version release sous Windows.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    atropos_lib::run()
}
