class Adc < Formula
  include Language::Python::Virtualenv

  desc "CLI for Margelo Cloud Devices"
  homepage "https://platform.callstack.com"
  url "https://github.com/callstackincubator/adc/releases/download/v0.6.1/agent-device-cloud-cli-0.6.1.tar.gz"
  sha256 "e39cf60a8f30497072488714b15a4bbb0b75b87ec481eeb5588ce0557b02d754"
  version "0.6.1"

  depends_on "python@3.14"

  resource "anyio" do
    url "https://files.pythonhosted.org/packages/a9/16/7757fb84c819accc7d7e9af5291b261e4abb8627ee040f99e7d35ef2457a/anyio-4.16.0-py3-none-any.whl"
    sha256 "c66ae634e0b8228396b801741beb3294326d4b6102f7bba4041c0dfb58c29026"
  end

  resource "certifi" do
    url "https://files.pythonhosted.org/packages/6d/39/5eec3296860b94ac20bb8ed807725b88f6adfab3f343df592afd975f5f86/certifi-2026.11.20-py3-none-any.whl"
    sha256 "7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f"
  end

  resource "h11" do
    url "https://files.pythonhosted.org/packages/04/4b/29cac41a4d98d144bf5f6d33995617b185d14b22401f75ca86f384e87ff1/h11-0.16.0-py3-none-any.whl"
    sha256 "63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86"
  end

  resource "httpcore" do
    url "https://files.pythonhosted.org/packages/7e/f5/f66802a942d491edb555dd61e3a9961140fd64c90bce1eafd741609d334d/httpcore-1.0.9-py3-none-any.whl"
    sha256 "2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55"
  end

  resource "httpx" do
    url "https://files.pythonhosted.org/packages/2a/39/e50c7c3a983047577ee07d2a9e53faf5a69493943ec3f6a384bdc792deb2/httpx-0.28.1-py3-none-any.whl"
    sha256 "d909fcccc110f8c7faf814ca82a9a4d816bc5a6dbfea25d6591d6985b8ba59ad"
  end

  resource "idna" do
    url "https://files.pythonhosted.org/packages/30/a7/caf58945e4b58d65a2e1600a58874c054186ed409c4ea39de423a0862dcb/idna-3.22-py3-none-any.whl"
    sha256 "31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4"
  end

  resource "setuptools" do
    url "https://files.pythonhosted.org/packages/ef/55/6dc6d6bb953bdfc52519a0059592c52b6e3b8ad51cf8256dffceb55b0610/setuptools-84.2.1-py3-none-any.whl"
    sha256 "ca140b45d5325a9478f880e351484f62fef15f336462e449ca0c03c873d589c2"
  end

  resource "typing_extensions" do
    url "https://files.pythonhosted.org/packages/49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/typing_extensions-4.16.0-py3-none-any.whl"
    sha256 "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8"
  end

  resource "websockets" do
    url "https://files.pythonhosted.org/packages/eb/27/9db924cb0dbf22eade78d98fbae77790f9bf6bc729e6ab29aef9d68e4156/websockets-17.4-py3-none-any.whl"
    sha256 "c6bd2c9781915592b209160d0f017d4c7c82ad53075e6b0c24d2a89299e7f9e9"
  end

  def install
    ENV["PIP_NO_INDEX"] = "1"
    python = Formula["python@3.14"].opt_bin/"python3.14"
    venv = virtualenv_create(libexec, python, system_site_packages: false)
    venv.pip_install resources, build_isolation: false
    venv.pip_install buildpath, build_isolation: false
    bin.install_symlink libexec/"bin/adc"
  end

  def caveats
    <<~EOS
      For commands that connect to devices with adb, install Android Platform Tools:
        brew install --cask android-platform-tools
      To use adc mirror, also install scrcpy:
        brew install scrcpy
    EOS
  end

  test do
    assert_match "On-demand Android devices", shell_output("#{bin}/adc --help")
    assert_match "--switch", shell_output("#{bin}/adc login --help")
    assert_match "device-options", shell_output("#{bin}/adc --help")
    assert_match "--api-level", shell_output("#{bin}/adc provision --help")
    assert_match "--form-factor", shell_output("#{bin}/adc provision --help")
    assert_match "--full-resolution", shell_output("#{bin}/adc mirror --help")
    assert_match "--performance-class", shell_output("#{bin}/adc run --help")
    assert_match "--max-duration-seconds", shell_output("#{bin}/adc provision --help")
    refute_predicate bin/"adc-mcp", :exist?
  end
end
