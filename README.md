# Coletor de estações e dados meteorológicos

Este projeto reúne scripts em Python para consultar, catalogar e baixar dados de estações meteorológicas dos sistemas CEMADEN e INMET.

## O que o projeto faz

- Busca e organiza catálogos de estações do CEMADEN e do INMET.
- Baixa séries históricas de dados meteorológicos para uma estação e período informados.
- Gera arquivos CSV para posterior análise, integração ou uso em outras aplicações.

## Estrutura principal

- main.py: coletor interativo do CEMADEN via API PED.
- main_full_automatic.py: versão mais automatizada para execução em lote.
- cemaden_lista_estacoes.py: cria um catálogo de estações do CEMADEN por UF.
- cemaden_adapter.py: adaptador simplificado para reutilizar o fluxo do coletor CEMADEN.
- inmet_crawler.py: coleta o catálogo de estações do INMET.
- inmet_busca_estacoes.py: busca e filtra estações a partir do catálogo do INMET.
- inmet_baixar_dados.py: baixa os dados meteorológicos do INMET usando Playwright.

## Requisitos

- Python 3.9 ou superior
- Bibliotecas padrão do Python
- Playwright para o fluxo de download do INMET

Instale o Playwright com:

```bash
pip install playwright
playwright install
```

## Configuração

Crie um arquivo .env na raiz do projeto com as variáveis necessárias, por exemplo:

```env
EMAIL=seu_email@example.com
PASSWORD=sua_senha
REQUEST_DELAY_SECONDS=2
ACCOUNT_COOLDOWN_SECONDS=60
```

Para o fluxo do CEMADEN, o script pode também usar contas alternativas com os nomes:

```env
EMAIL2=outra_conta@example.com
PASSWORD2=sua_senha
```

## Como usar

### 1. CEMADEN - catálogo de estações

```bash
python cemaden_lista_estacoes.py
```

O script pede:
- a UF (por exemplo SP)
- o nome do arquivo CSV de saída

### 2. CEMADEN - baixar dados

```bash
python main.py
```

Ele solicita:
- código IBGE da cidade
- rede e sensor
- intervalo de datas
- nome do arquivo de saída

### 3. INMET - gerar catálogo de estações

```bash
python inmet_crawler.py --estado SP --saida inmet_estacoes_brasil.csv
```

### 4. INMET - buscar estações

```bash
python inmet_busca_estacoes.py --estado SP --cidade sao --codigo 83659
```

### 5. INMET - baixar dados para uma estação

```bash
python inmet_baixar_dados.py --estado SP --codigo 83659 --inicio 2024-01-01 --fim 2024-01-31 --saida dados_inmet.csv
```

## Saídas

Os arquivos gerados ficam geralmente na raiz do projeto ou na pasta saida_estacoes/.

## Observações

- O acesso aos serviços pode depender de autenticação, limites de taxa e disponibilidade das APIs.
- Alguns fluxos usam reprocessamento e recuperação automática, então rodar novamente o mesmo comando pode continuar de onde parou.
- Em ambientes com rede instável, pode ser necessário repetir a execução.

## Licença

Este projeto é utilizado para fins de coleta e análise de dados meteorológicos e não inclui uma licença definida explicitamente.
