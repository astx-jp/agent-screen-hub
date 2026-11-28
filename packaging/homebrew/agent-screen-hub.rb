class AgentScreenHub < Formula
  desc "Manage named coding-agent sessions on macOS"
  homepage "https://github.com/astx-jp/agent-screen-hub"
  # Replace the version and digest with the released tag and its tarball SHA-256.
  url "https://github.com/astx-jp/agent-screen-hub/archive/refs/tags/v0.0.0.tar.gz"
  sha256 "0000000000000000000000000000000000000000000000000000000000000000"
  license "MIT"

  depends_on :macos
  depends_on "python@3.13"
  depends_on "screen"

  def install
    libexec.install "bin", "config", "hooks", "launchagents", "install.sh"
    (libexec/".setup-bin-dir").write "#{opt_libexec}/bin\n"
    (libexec/"bin/python3").make_symlink Formula["python@3.13"].opt_bin/"python3.13"
    %w[sc sc-req sc-spawn sc-spawner.sh wk wk-req wk-spawn wk-spawner.sh].each do |name|
      (bin/name).write <<~SH
        #!/bin/bash
        if [ -z "${VIRTUAL_ENV:-}" ]; then export PATH="#{opt_libexec}/bin:$PATH"; fi
        exec "#{opt_libexec}/bin/#{name}" "$@"
      SH
      (bin/name).chmod 0755
    end
  end

  def caveats
    <<~EOS
      Run `sc setup` to create configuration and LaunchAgent files.
      Run `sc setup --load-agent` only when you want the spawner registered.
      Codex sessions also need Python websockets >= 12; see the release guide.
    EOS
  end

  test do
    assert_match "sc setup", shell_output("#{bin}/sc setup --help")
  end
end
