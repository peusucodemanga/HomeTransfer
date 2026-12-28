# HomeTransfer

Sempre tive um problema chato de passar arquivos pelo WhatsApp Web ou ter que fazer upload no Drive, então fiz esse aplicativo para poder passar pelo próprio navegador já que sempre era algo do meu celular para algum PC ou vice-versa!

## O que ele faz

- Abre uma janela própria de app no PC (sem abrir guia do navegador) e sobe um site leve na sua rede Wi-Fi.
- Aceita **qualquer tipo de arquivo** (foto, vídeo, PDF, ZIP, APK, documento, o que precisar) sem comprimir e sem perder qualidade.
- Passa tudo direto no seu Wi-Fi, sem subir nada pra nuvem.
- Já gera o **QR Code** na tela do app pra você só apontar a câmera do celular.
- Tem botão no topo pra **desligar e religar o servidor** sem precisar fechar o app.
- Também tem um campinho de **texto / link rápido** pra copiar e colar coisas entre o PC e o celular na hora.

## Como usar

### Jeito mais fácil (Windows — só baixar e abrir)
1. Baixe o executável **[HomeTransfer.exe](https://github.com/peusucodemanga/HomeTransfer/releases/latest/download/HomeTransfer.exe)** na aba **[Releases](https://github.com/peusucodemanga/HomeTransfer/releases/latest)**.
2. Dê dois cliques no `HomeTransfer.exe` — não precisa instalar Python nem nada (se o Firewall do Windows perguntar na primeira vez, clique em **Permitir acesso** na rede privada).

### Rodando pelo código-fonte (Windows, Linux ou Mac)
Se preferir rodar direto com **Python 3** (não precisa instalar nenhuma biblioteca extra):

```bash
python app.pyw
```

Ou pra rodar **só o servidor** no terminal (sem a janela do app):

```bash
python server.py
```

---

### Conectando o celular e passando arquivos
1. Deixe o celular e o PC no **mesmo Wi-Fi** e aponte a câmera do celular pro **QR Code** que aparece no lado direito do app (ou digite o endereço `http://SEU-IP:8766/` no navegador do celular).
2. **Celular → PC:** no site do celular, toque em **Enviar arquivos** e escolha o que quiser. Ele aparece na hora na lista do app do PC e vai direto pra sua pasta `Downloads`.
3. **PC → Celular:** no app do PC, clique em **Anexar arquivos** e escolha qualquer arquivo do computador pra liberar o download no celular — um por um ou tudo junto em `.zip`.
4. **Ligar / desligar o site:** clique no botão **Desligar servidor / Ligar servidor** no topo do app pra pausar ou religar o link na hora sem fechar a janela.
5. **Links / textos rápidos:** cola no campo de texto de um lado e clica em **Copiar** no outro.

> **Dica:** se o endereço não abrir no celular, confere se os dois estão no mesmo Wi-Fi, se o Firewall liberou o `HomeTransfer.exe` (ou o Python) na rede local e se não tem VPN ligada.

## Arquivos do projeto

- `app.pyw` - aplicativo nativo do PC (janela com lista de arquivos, QR Code e botão de ligar/desligar o servidor).
- `server.py` - servidor local Wi-Fi que abre o site pro celular (embutido no app e também roda sozinho).
- `make_icon.py` - script que gera os ícones `hometransfer.ico` / `hometransfer.png`.
