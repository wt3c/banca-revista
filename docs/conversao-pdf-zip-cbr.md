# Conversão de PDF, ZIP, EPUB e MOBI para CBR

## Objetivo

A ferramenta converte PDFs e ZIPs em RAR 5 com extensão `.cbr`, sem alterar os arquivos originais; na execução
real (`--execute`) os originais publicados vão para a Lixeira, salvo com `--keep-originals`. A origem inicial é:

```text
/home/boladuz/Downloads/Telegram Desktop
```

As saídas convertidas nunca são criadas nessa pasta. A única escrita permitida nela é a extração de contêineres,
descrita abaixo. Um destino existente não é sobrescrito.

## Conversão individual

Use o mesmo comando para PDF ou ZIP; o formato real é detectado pelo cabeçalho:

```bash
uv run banca-revista to-cbr "/caminho/origem.pdf" "/caminho/resultado.cbr"
uv run banca-revista to-cbr "/caminho/colecao.zip" "/caminho/resultado.cbr"
```

Ao concluir, o comando informa formato detectado, estratégia, quantidade de páginas e nome da capa.

## Estratégias para PDF

No modo `auto`, a ferramenta usa extração sem perdas quando o PDF contém exatamente uma imagem JPEG em cada página.
Os bytes dos JPEGs são preservados, evitando uma nova compressão.

PDFs com texto, vetores, várias imagens por página ou formatos internos diferentes são renderizados com Poppler. O
padrão é JPEG com qualidade 92 a 200 DPI. As opções podem forçar uma estratégia:

```bash
uv run banca-revista to-cbr origem.pdf resultado.cbr --pdf-mode lossless
uv run banca-revista to-cbr origem.pdf resultado.cbr --pdf-mode render --dpi 300
```

O modo `lossless` falha em vez de degradar silenciosamente quando a estrutura não é compatível. PDFs protegidos por
senha são rejeitados.

## Estratégias para ZIP

A estrutura é detectada automaticamente:

- ZIP de imagens: as imagens são ordenadas naturalmente e copiadas sem alteração;
- um `.psd` ao lado de uma imagem com o mesmo nome (ex.: `004.psd` e `004.jpg`) é o arquivo de trabalho do
  Photoshop daquela página: é ignorado. Um `.psd` sem imagem correspondente torna o ZIP ambíguo;
- pacote HTML do Calibre (só `.html`/`.xhtml`, `.css` e imagens, sem `META-INF/container.xml`): as páginas HTML
  seguem a ordem natural do nome e cada uma contribui as imagens que referencia (estratégia `html-images`). O
  cabeçalho do template do Calibre é ignorado: `calibreMeta` (título e autor), `calibreEbNavTop`/`calibreEbNav`
  (navegação) e `calibreToc`/`calibreTocIndex` (sumário). Uma única imagem não referenciada é a capa, que o Calibre
  grava sem página, e entra como primeira página; texto visível acima de 80 caracteres, referência inexistente ou
  insegura e mais de uma imagem não referenciada rejeitam o arquivo;
- ZIP ou RAR com `.cbr`, `.cbz`, `.pdf`, `.epub`, `.mobi` ou outro pacote (`.zip`, `.rar`, `.7z`): é um contêiner
  (ver abaixo); o `to-cbr` o recusa e indica o comando `batch`;
- ZIP com duas ou mais pastas de topo com imagens, sem imagens na raiz e sem HTML: é um contêiner de edições, uma
  por pasta (ver abaixo);
- conteúdo misto ou desconhecido: a conversão é rejeitada como ambígua.

## Estratégias para EPUB e MOBI

Livros de mangá em EPUB ou MOBI viram CBR com as mesmas imagens, sem recompressão do lado desta ferramenta:

- EPUB (ZIP cujo membro `mimetype` é `application/epub+zip`): a ordem vem do `spine` do OPF; cada documento
  contribui as imagens referenciadas (`img`, `image` em SVG, `object`); documentos SVG e imagens soltas no `spine`
  também valem, e qualquer outro tipo de item é recusado em vez de sumir em silêncio. A capa declarada em
  `<meta name="cover">` entra primeiro quando não está no `spine`. Só a repetição imediata da mesma imagem é
  descartada; uma imagem que volta mais adiante é página legítima e fica. Estratégia `epub-images`; as regras de
  texto, referências e caminhos inseguros são as do pacote HTML;
- MOBI (`BOOKMOBI` no deslocamento 60): o `ebook-convert` do Calibre gera um EPUB temporário, que segue o caminho
  acima (estratégia `mobi-ebook-convert`, limite de 600 s). As imagens vêm do que o MOBI guarda; o `ebook-convert`
  pode tê-las reprocessado, então os bytes não são garantidos iguais aos de uma edição em outro formato;
- no MOBI, as páginas são só o fluxo de leitura. A capa EXTH, que o Calibre transforma em `titlepage.xhtml`
  (`guide` do tipo `cover`), fica de fora: nos MOBIs do acervo ela é cópia recomprimida da página 1 (hash diferente,
  RMSE ~0,001) e viraria página duplicada. O `ebook-convert` roda com `--no-default-epub-cover` para não fabricar
  capa de texto. Se um MOBI tiver capa que não esteja no fluxo, ela não entra no CBR;
- o `ebook-convert` roda num ambiente sem o venv ativo: o script usa `#!/usr/bin/env python3`, e o Python do venv
  não carrega o Calibre;
- a quantidade de páginas de um MOBI só é conhecida na conversão: uma saída já existente vinda de MOBI nunca é
  validada, e o original fica na origem.

O mesmo título em EPUB e em MOBI com nomes diferentes gera dois CBR; cabe ao usuário escolher um.

## Estratégia para 7-Zip (CB7)

Há `.cbr` que na verdade são 7-Zip (assinatura `7z\xbc\xaf\x27\x1c`); o formato vem do cabeçalho, não da extensão.
A leitura usa o executável `7z` (pacote `7zip`) e segue o mesmo contrato do RAR:

- `7z t` testa a integridade e `7z l -slt` lista as entradas antes de qualquer escrita;
- recusa entrada cifrada (campo `Encrypted`), cabeçalho cifrado e link simbólico (modo Unix `l...` em `Attributes`);
  nomes absolutos ou com `..` são recusados por `plan_pages`;
- uma senha falsa e fixa é sempre passada, para o `7z` falhar em vez de pedir senha no terminal;
- as páginas são extraídas de uma vez numa pasta temporária isolada (estratégia `7z-normalized`). 7-Zip costuma ser
  sólido: ler página a página descompactaria o bloco inteiro a cada página (medido: ~0,7 s por página num volume de
  21 páginas, contra 0,7 s para extrair tudo);
- num contêiner 7-Zip de quadrinhos, cada quadrinho é lido por stream (`7z e -so -spd`), sem curingas no nome.

As páginas finais recebem nomes sequenciais como `000001.jpg`. Isso elimina colisões entre edições sem modificar os
bytes das imagens.

## Contêineres de quadrinhos

Antes de converter um ZIP, RAR ou 7-Zip, o conteúdo é analisado. Se houver imagens, o arquivo é tratado como um
quadrinho normal. Se houver `.cbr`, `.cbz`, `.pdf`, `.epub`, `.mobi`, `.zip`, `.rar` ou `.7z`, ele é um contêiner:
no lote, cada arquivo é extraído para a mesma pasta do contêiner e depois convertido individualmente (ou, se for
outro pacote, analisado de novo), gerando um `.cbr` por edição na biblioteca.

Um ZIP com duas ou mais pastas de topo com imagens, sem imagens na raiz e sem HTML (ex.: um omnibus com uma pasta
por edição) também é contêiner: cada pasta vira um `<pasta>.cbz` na mesma pasta do contêiner, com as entradas
relativas à pasta, sem compressão e com data fixa (o mesmo ZIP gera sempre o mesmo `.cbz`, o que mantém a
reexecução idempotente). Um quadrinho único com capítulos em pastas de topo também é dividido assim.

Regras da extração:

- o mesmo título (mesmo nome sem extensão) em formatos diferentes no contêiner é extraído uma vez só, pela ordem
  `.cbr`/`.cbz` > `.pdf` > `.epub` > `.mobi`; a cópia descartada fica só no contêiner e aparece no relatório como
  "duplicata ignorada". Empate (ex.: dois `.cbz` em pastas diferentes) ou pacote (`.zip`, `.rar`, `.7z`) com o
  mesmo nome continua recusando o contêiner inteiro;
- a simulação não extrai nada; apenas lista o que seria extraído na fase `extract`;
- o contêiner original nunca é alterado; só sai da origem para a Lixeira (veja abaixo);
- cada arquivo é gravado em temporário oculto (`.banca-*.tmp`), validado pelo cabeçalho e publicado sem sobrescrita;
- um arquivo homônimo com o mesmo SHA-256 é reaproveitado, o que torna a reexecução idempotente; com conteúdo
  diferente, o contêiner falha e o lote continua;
- quadrinhos que produziriam a mesma saída (`X.pdf` e `X.cbz`, ou um `X.pdf` já presente na pasta), caminhos
  inseguros ou entradas com senha fazem só aquele contêiner falhar, antes de qualquer escrita;
- havendo imagens, o arquivo é um quadrinho comum mesmo que traga um `.pdf`/`.cbr` extra: o ZIP continua rejeitado
  como ambíguo e o RAR converte apenas as imagens, como antes;
- temporários `.banca-*` deixados por uma interrupção são ignorados pelo planejamento;
- contêineres extraídos que contenham outros contêineres são extraídos na mesma execução;
- se a extração falhar no meio, os arquivos já publicados permanecem, pois são cópias íntegras do conteúdo.

## Processamento em lote

O modo em lote inspeciona, pelo conteúdo, os arquivos no primeiro nível da pasta e executa para cada entrada suportada:

1. converte PDF, ZIP, RAR ou 7-Zip para um CBR verdadeiro em RAR 5;
2. coloca as páginas diretamente na raiz e valida ordem, quantidade e conteúdo;
3. aplica OCR nas duas primeiras imagens e consulta o catálogo NDL quando encontra um ISBN válido;
4. grava os metadados encontrados e publica a cópia validada em `~/banca`.

Sem `--execute`, ele apenas imprime o plano JSON e não cria o diretório de saída:

```bash
uv run banca-revista batch-to-cbr
```

Revise cuidadosamente o plano: a pasta atual também contém livros PDF que não são quadrinhos. Formatos não suportados
ficam registrados como `unsupported`, sem serem alterados. Arquivos que nunca são quadrinhos são ignorados pela
extensão, sem abrir o conteúdo, com o detalhe `ignorado pela extensão .<ext>` (lista em `IGNORED_EXTENSIONS`, em
`batch.py`): Office (`.xlsx`, `.xls`, `.docx`, `.doc`, `.pptx`, `.ppt`, `.odt`, `.ods`, `.odp`, `.csv`), edição de
imagem (`.psd`, `.ai`, `.xcf`), texto e atalhos (`.txt`, `.nfo`, `.md`, `.url`, `.html`, `.htm`) e executáveis
(`.exe`, `.msi`, `.apk`, `.deb`, `.appimage`, `.sh`). A lista é necessária porque `.xlsx` e `.docx` são ZIP e, pelo
conteúdo, virariam uma conversão que falha a cada lote. Para executar:

```bash
uv run banca-revista batch-to-cbr --execute
```

Cada falha é isolada e registrada. Saídas existentes são marcadas como `skipped`; os itens seguintes continuam sendo
processados. O primeiro relatório é `conversion-report.json`; lotes posteriores usam sufixos sequenciais sem
sobrescrever o histórico. "Mover" neste fluxo significa publicar a cópia processada em `~/banca` após as
validações e só então enviar o original à Lixeira; com `--keep-originals`, a pasta de origem permanece intacta.

### Remoção dos originais publicados

Por padrão (desde 2026-11-23, a pedido do usuário), ao fim da execução real os originais publicados vão para a
Lixeira do usuário
(`$XDG_DATA_HOME/Trash`, especificação freedesktop.org), de onde podem ser restaurados pelo gerenciador de arquivos.
Na origem ficam apenas os arquivos que exigem atenção.

- Saem os itens `processed` nesta execução. `failed` e `unsupported` ficam.
- Um item `skipped` (a saída já existia em `~/banca`) só sai se a saída for validada: RAR íntegro (`unrar t`) e com
  a mesma quantidade de páginas que a conversão da origem produziria. O nome da saída sozinho não prova que aquele
  original está publicado; se a validação falhar, o motivo fica no relatório (`não validada: ...`).
  Sem remoção (`--keep-originals`), essa validação nem é feita.
- Um contêiner sai só depois que todos os quadrinhos extraídos dele saíram; vale também para contêineres aninhados.
- A remoção é feita por `link` + `unlink`, com o nome reservado pelo `.trashinfo`: nunca copia, nunca apaga em
  definitivo e nunca sobrescreve um item da Lixeira (nomes repetidos recebem sufixo `.2`, `.3`...).
- Exige que a origem esteja na mesma partição da Lixeira. Se o envio falhar, o original fica, o item continua
  `processed` e o motivo aparece no relatório (`original mantido: ...`) e na tabela de originais mantidos.
- A simulação nunca remove nada; ela apenas informa que a remoção está ativa.
- `--remove-originals` continua aceito por compatibilidade, mas é o comportamento padrão.

```bash
uv run banca-revista batch-to-cbr --execute                    # publica e envia os originais à Lixeira
uv run banca-revista batch-to-cbr --execute --keep-originals   # publica e mantém a origem intacta
```

Por padrão, até 10 arquivos percorrem seus pipelines completos em processos independentes. As etapas de um arquivo
são sequenciais porque normalização, OCR, enriquecimento e publicação dependem da etapa anterior. Arquivos diferentes
avançam em paralelo, podem terminar fora de ordem e permanecem na ordenação natural do relatório:

```bash
uv run banca-revista batch-to-cbr \
  "/home/boladuz/Downloads/Telegram Desktop" \
  ~/banca \
  --execute \
  --workers 10
```

Use um valor menor quando memória, disco ou limites de serviços externos forem mais restritos. `--no-lookup-isbn`
evita consultas ao catálogo durante o lote e elimina o risco de limitação de requisições pelo serviço.

O relatório inclui os metadados efetivamente gravados. Se as duas primeiras imagens não contiverem um ISBN legível,
o arquivo ainda é publicado com os campos confiáveis obtidos do nome e recebe um aviso explícito no relatório.

O comando não cria CBRs criptografados. Para corrigir saídas de uma versão anterior, `--replace-existing` mantém o
arquivo atual até a nova cópia sem senha passar por todas as validações e então realiza uma substituição atômica.

Durante a execução, barras coloridas apresentam o progresso total e por fase, percentual, quantidade concluída, tempo
decorrido, workers ativos, fila restante e a etapa de cada arquivo em andamento. O painel de encerramento separa
sucessos, avisos, arquivos ignorados, falhas e ISBNs encontrados. Use `--json` quando outro programa precisar consumir
a saída; o relatório em arquivo continua sendo salvo normalmente nas execuções.

## Validação

Antes de publicar a saída, a ferramenta:

1. testa CRC do ZIP ou integridade do RAR ou do 7-Zip;
2. rejeita caminhos absolutos e travessia por `..`;
3. cria o RAR em diretório temporário no mesmo filesystem do destino;
4. testa integralmente o RAR criado;
5. compara ordem, quantidade e SHA-256 de todas as páginas;
6. publica sem uma janela de sobrescrita.

Nos testes reais desta etapa:

```text
Prometheus - Fogo e Pedra 01.pdf
  estratégia: pdf-lossless
  páginas: 22

Wolverine - O Fim.zip
  estrutura: 6 CBRs internos
  estratégia: zip-nested-cbr (substituída pela extração de contêineres)
  páginas finais: 149
```

O Calibre reconheceu a primeira página como capa nos dois resultados, e o SHA-256 da capa extraída foi idêntico ao
primeiro membro do respectivo CBR.
