// For packaging the TV app by hand: copy to config.js (scripts/install-tv.sh writes it for you).
// The TV token can only read the feed, dismiss messages and send the TV back to art.
window.FRAME_CONFIG = {
  backend: "https://frame.example.org",
  token: "PASTE-THE-TV-TOKEN"
};
