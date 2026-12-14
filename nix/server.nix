# chat-cards-server: the server alone, for a host that never runs the video
# tools. The same sources and the same `bin/chat-cards` as ./package.nix, built
# without the two things that package carries for `chat-cards-video` and
# `chat-cards-overlay`: ffmpeg on PATH and the font. Those two commands are
# left out with them: a host that wants the video tools takes the full package.
#
# Measured with this flake's nixpkgs: a closure of 222 MiB in 40 store paths,
# where the full package has 470 MiB in 140. The 248 MiB between the two are
# ffmpeg, the libraries only ffmpeg needs, and the font. The difference matters
# where the package is fetched or built on the machine that runs it and nothing
# there edits video: a stream box that runs the server as a mailroom plugin
# (docs/guides/mailroom-plugin.md).
#
# Nothing uses this package unless asked to: `packages.<system>.chat-cards`,
# the overlay and the NixOS module's default `package` are the full package,
# the same derivation as before this file existed. To run the service on this
# one:
#   services.chat-cards.package = chat-cards.packages.${system}.chat-cards-server;
{chat-cards}:
chat-cards.overridePythonAttrs (_: {
  pname = "chat-cards-server";

  # Every wrapper argument of ./package.nix is for the video tools. One the
  # server needs would have to be repeated here.
  makeWrapperArgs = [];

  # Before the fixup phase wraps what is in bin/.
  postInstall = ''
    rm $out/bin/chat-cards-video $out/bin/chat-cards-overlay
  '';
})
