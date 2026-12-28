# HomeTransfer

Sempre tive um problema chato de passar arquivos pelo WhatsApp Web ou ter que fazer upload no Drive, então fiz esse aplicativo para poder passar pelo próprio navegador já que sempre era algo do meu celular para algum PC ou vice-versa!

## O que ele faz

- Abre uma janela própria de app no PC (sem abrir guia do navegador) e sobe um site leve na sua rede Wi-Fi.
- Aceita **qualquer tipo de arquivo** (foto, vídeo, PDF, ZIP, APK, documento, o que precisar) sem comprimir e sem perder qualidade.
- Passa tudo direto no seu Wi-Fi, sem subir nada pra nuvem.
- Já gera o **QR Code** na tela do app pra você só apontar a câmera do celular.
- Também tem um campinho de **texto / link rápido** pra copiar e colar coisas entre o PC e o celular na hora.

## Como usar

Você só precisa ter **Python 3** instalado (não precisa baixar nenhuma biblioteca extra, usa só o que já vem no Python).

### 1. Abra o app no PC
Clone ou baixe o repositório e rode:

```bash
python app.pyw
```

*(No Windows, dá pra abrir clicando direto em `app.pyw` também.)*

Se quiser rodar **só o servidor** sem a janela do app (funciona em Windows, Linux ou Mac):

```bash
python server.py
```

### 2. Conecte o celular
Deixe o celular e o PC no **mesmo Wi-Fi** e aponte a câmera do celular pro **QR Code** que aparece no lado direito do app (ou digite o endereço `http://SEU-IP:8766/` no navegador do celular).

### 3. Mande e baixe os arquivos
- **Celular → PC:** no site do celular, toque em **Enviar arquivos** e escolha o que quiser. Ele aparece na hora na lista do app do PC e fica salvo em `Downloads/Transferir-Celular`.
- **PC → Celular:** no app do PC, clique em **Anexar arquivos** (ou jogue direto na pasta `Downloads/Transferir-Celular`) e baixe pelo celular — um por um ou tudo junto em `.zip`.
- **Links / textos rápidos:** cola no campo de texto de um lado e clica em **Copiar** no outro.

> **Dica:** se o endereço não abrir no celular, confere se os dois estão no mesmo Wi-Fi, se o Firewall liberou o Python na rede local e se não tem VPN ligada.

## Arquivos do projeto

- `app.pyw` - aplicativo nativo do PC (janela com lista de arquivos, QR Code e controle do servidor).
- `server.py` - servidor local Wi-Fi que abre o site pro celular.
- `make_icon.py` - script que gera o ícone `transferir.ico` pra colocar no atalho.
