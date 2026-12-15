# Forbind en Bambu Lab-printer til Fjord3D

## Første test uden at starte et print

1. Log på Fjord3D via HTTPS med din administratorkonto. Vælg **Printere → Forbind printer**. Du kan også vælge **Printer** i sliceren.
2. Stå ved den ledige printer. Åbn **⚙ Settings → LAN Only**, slå **LAN Only** til og bekræft på skærmen. Det afbryder Bambu Cloud og Handy. Bambu Studio på en pc på samme netværk kan fortsat forbinde lokalt.
3. Rul ned på samme side. **Developer Mode (only for 3D printing)** tillader lokal styring, hvor firmwaren understøtter det. Læs beskeden på printeren og brug kun denne mulighed på et betroet netværk. **LAN Only Liveview** er valgfrit og skal være slået til for at se video.
4. Fjord3D søger i otte sekunder på serverens lokalnet. Én printer udfylder tomme felter automatisk. Ved flere printere vælger du en fra listen. Kontrollér IP og SN, og indtast printerens **Access Code**. Hvis søgningen ikke finder printeren, kan du trykke **Søg igen** eller udfylde felterne selv. Brug **IP** og den aktuelle **Access Code** fra LAN Only. Se også under **Network**. Find printerens **SN** under **Settings → Device → Serial Number**, **Device and Serial Number** eller **Device Info**, afhængigt af firmware. Du kan også bruge printerens mærkat. Brug serienummeret for selve printeren.
5. Sammenhold IP og serienummer med displayet. Vælg **Tjek certifikat**. På trin 4 kontakter Fjord3D automatisk printeren uden at sende LAN-koden. Når printeren svarer, går guiden videre til trin 5, hvor du kan se og godkende de digitale fingeraftryk. Hvis printeren ikke svarer, kan du vælge **Prøv igen** eller **Tilbage**. Godkend kun på et netværk, du har tillid til. Ved en uventet ændring skal du afbryde og kontrollere adressen og printeren.
6. Vælg **Test forbindelse**. Testen læser status, prøver at modtage ét kamerabillede og beder om de gemte Flow Dynamics-værdier. Filkanalen kontrolleres med en TLS-forbindelse. Testen overfører ingen printfil og kan derfor ikke afgøre, om firmwaren tillader overførsel og printstart.
7. Vælg **Næste**. Fjord3D finder modellen ud fra serienummeret eller printerens svar. Hvis ingen af delene identificerer modellen, kan du vælge den manuelt og teste igen. Fjord3D foreslår printerens navn, hvis den oplyser det, og ellers modelnavnet. Du kan rette navnet inden **Gem forbindelse** eller senere via **Redigér**. Kontrollér navn, serienummer, temperaturer og AMS på kortet. Åbn **Livekamera** og **Hent K-værdier**. Sammenlign venstre og højre dyse med Bambu Studio. Du kan lukke tabellen uden at gemme noget.

På pc'en kan du gå til **Device** i Bambu Studio, vælge printeren under **Other Devices** eller **LAN** og indtaste den samme LAN-kode. Når du er væk hjemmefra, logger du på Fjord3D som normalt. Printeren skal kun være tilgængelig fra lokalnettet.

**H3C** tilføjes i samme guide. Nogle firmwareversioner placerer LAN-indstillingerne under **Settings → Network**. Tjek den monterede dyses og magasinets placering, diameter og flow på selve printeren. Sammenhold dem med tabellen. Et hotend kan være flyttet fra sin plads i magasinet. Fjord3D bruger den position og adresse, firmwaren oplyser. Almindelige AMS-pladser er ikke en pålidelig identifikation af et hotend.

## Printeroverblik på telefon og computer

Åbn **Printere** i Fjord3D eller **Printer** i sliceren. De to steder viser samme panel. Har du flere printere, starter **Printere** med ét kort pr. printer. Tryk på et kort for at åbne printeren eller **Alle printere** for at vende tilbage. Sliceren viser altid den valgte printer. Tryk på printernavnet for at skifte. Under **Printerstyring → Dyser** kan du se placering og diameter for hver dyse, printeren registrerer. På telefonen kan du skifte tilbage til **Objekter** eller **Opsætning** uden at lukke modellen.

- Tryk på kameraikonet ved printernavnet eller stryg til venstre på printerbilledet for at åbne **Livekamera**. Tryk på printerikonet eller stryg til højre for at lukke videoen. Kameraet kræver LAN Only Liveview.
- Du kan se op til to temperaturer ved siden af printeren. Resten vises under **Printerstyring**. Tryk på en temperatur for at se målt værdi og måltemperatur i °C. En streg betyder, at printeren ikke har sendt en måling. **Dyser** viser også hotends i magasinet, når printeren rapporterer dem.
- Tryk på printkortet for at se hele jobnavnet. Kortet viser fremdrift, lag og resterende tid, når printeren melder dem. Et miniaturebillede kræver, at printeren melder den samme printfil tilbage, som Fjord3D har sendt fra din konto, og at du stadig har adgang til den. Andre job vises med et symbol.
- Under **Filament** viser et flueben og en orange ramme, hvilke spoler printeren har ført frem til en dyse. Dysens navn står under spolen, når printeren oplyser det. Procenttallet viser, hvor meget der er tilbage på spolen. Et spørgsmålstegn betyder, at restmængden er ukendt. Tryk på en spole for flere oplysninger.
- **Tom** betyder, at printeren har meldt pladsen tom. **Ukendt** betyder, at materialet mangler i svaret. På H3C vises lige og ulige pladser i to rækker. En ekstern spole vises som **EXT**.
- Hvis printeren også er valgt til slicing, kan du fra en spoles detaljer vælge **Vis i opsætning**. Du vælger selv, om spolen skal bruges til modellen. **Filamentbibliotek** åbner dine profiler.

## Åbn sliceren

Vælg **Slicer** lige under **Printere** i menuen, eller vælg **Åbn slicer** på et printerkort. Vælg en lokal fil eller en model i biblioteket. Tjek printer og dyse under **Opsætning**. Hvis du allerede har sliceren åben, kan du vælge **Printer → Brug i slicer** på den ønskede printer. Du kan fortsat vælge en profil uden at forbinde en printer.

Brug blyanten ved pladenummeret til at navngive den aktive plade. Navnet vises over pladen og følger med, når du gemmer projektet som 3MF. **Skær** og **Farvelæg** viser kun den valgte model, så du også kan se undersiden. Maleværktøjer, farvevalg, fortryd, gentag og **Ryd maling** findes i topmenuen.

## Vælg spoler og dyser

1. Vælg **Opsætning → Tilsluttet printer**. Under **På printeren** ser du placeringen i AMS, materiale, farve og de oplysninger om dyse og restmængde, som printeren sender. Vælg **Synkronisér** efter et spoleskift.
2. Vælg **F1** under **Brug til**, og tryk på den første spole. Vælg **+ Tilføj filament** til næste farve. Du kan også vælge en profil i **Filamenter → Bibliotek**. Tjek profilnavnet, især ved spoler uden et kendt filament-id.
3. Vælg **Slice plade**. Fjord3D henter spolerne igen og viser **Automatisk match**. Kontrollér fordelingen, og vælg eventuelt en anden kompatibel spole eller dyse i listen på hver række. En gul markering kræver opmærksomhed. En manglende eller modstridende tildeling blokerer det tilsluttede valg.
4. På en printer med to ekstrudere kan F1 bruge højre dyse og F2 venstre. Flere AMS-spoler kan dele en dyse. H2C kan have flere hotends til højre. H3C og P3C følger det rapporterede magasin og den monterede dyses adresse. Tjek den fysiske placering, hvis to spoler har samme profil og farve.
5. Når du godkender, kontrolleres printeren igen. Har en spole eller dyse ændret sig, får du en ny oversigt. **Slice uden printer** bruger pladens profiler uden at reservere en AMS-plads. Begge valg opretter en printfil. Printstart skal godkendes særskilt.

## Farvelæg og gem et projekt

Vælg **Farvelæg** og en af farverne fra pladen. **Smart spand** fylder et sammenhængende område med ét tryk. Skru ned for vinklen for at stoppe ved svagere knæk. Slå **Farvegrænser** fra for at krydse en tidligere farve. Brug **Rund pensel** til detaljer, **Kugle** til begge sider af tynde vægge eller **Højdeinterval** til et bånd. F1 giver grundfarven tilbage. Brug pilene til at fortryde og gentage.

Tryk på disketteikonet **Gem projekt**, vælg et navn og en mappe, og gem. **Hent 3MF** giver en kopi af den redigerbare fil. Du kan også åbne den direkte fra biblioteket ved at vælge sliceren igen. Et eksisterende navn giver en ny fil med et nummer. Modellerne ligger i filen sammen med placeringer, filamenter og farver. Projektet kan derfor åbnes efter flytning af de oprindelige STL-filer.

Fjord3D husker egne pladeindstillinger og bruger de installerede profiler. I Bambu Studio gælder første plades printer og proces som projektets udgangspunkt. Kontrollér dem ved blandede plader. Foretrukne AMS-pladser er knyttet til din konto og printerforbindelse. Filen indeholder ingen LAN-koder eller serienumre fra forbindelsen. En `.gcode.3mf` er den særskilte printfil, der laves ved slicing.

Brug Fjord3D eller Bambu Studio for at bevare penselstrøg og farveskift inde i en trekant. Filen indeholder almindelig 3MF-geometri og grundfarver. På malede flader bruger Bambu Studio også feltet `paint_color`. Andre programmer kan springe detaljerne over, og strenge 3MF-læsere kan afvise det ekstra felt.

## Hvis en funktion mangler

| Resultat | Hvad du kan gøre |
| --- | --- |
| Ingen kontakt | Kontrollér IP efter skift til LAN Only. Fjord3D-serveren skal kunne nå printerens netværk. En fast DHCP-tildeling gør adressen stabil. |
| Afvist login | Tjek den aktuelle Access Code på skærmen og vælg **Redigér**. Koden sendes aldrig tilbage fra Fjord3D til browseren. |
| Login lykkes, status mangler | Kontrollér printerens SN og den lokale adgang på skærmen. Et navn som `3DP-…` er ikke et serienummer. |
| Kamera mangler | Kontrollér LAN Only Liveview, luk andre kameravisninger og prøv igen. Aktivér en ny kamerakanal via **Redigér → Tjek certifikat**. Kameraet er valgfrit. |
| Filkanalen mangler | Tjek Developer Mode og den lokale forbindelse til filoverførsel. Test via **Redigér** for at godkende kanalens certifikat. |
| K-tabellen mangler | Kontrollér firmwarens adgang til kalibreringsdata. Hvis kun aktuelle AMS-værdier kan læses, markeres de særskilt. Gemte tabeller bevares. |
| Certifikatet er ændret | Stop og undersøg årsagen. Kontrollér printeren fysisk. Ved en kendt ændring skal du godkende de nye fingeraftryk og indtaste koden igen. |

I **Forbindelse og beskeder** kan du teste, redigere og fjerne en forbindelse. En fjernelse bevarer dine tidligere K-tabeller og filamentprofiler. Status overvåges pr. printer. Valgfrie beskeder ved afslutning og fejl kræver, at Fjord3D stadig er åbent og browseren tillader statusopdateringer. Telefoner kan sætte fanen i dvale. Video slukkes, når visningen lukkes eller fanen skjules.

## Gemte K-værdier

**Hent K-værdier** spørger efter hele den gemte tabel og filtrerer derefter visningen efter dyse. Felter, som firmwaren udelader, kan stå uden værdi. Nye, ændrede og fjernede rækker sammenlignes med senest godkendte tabel for samme konto og printerserienummer. **Gem hele tabellen på min konto** genlæser og kontrollerer tabellen og gemmer alle dyser som en ny version. En afvisning, ændring under godkendelse eller en tom tabel kan ikke overskrive din historik.

Hvis printeren rapporterer `cali_version`, kontrollerer Fjord3D den ved statusopdateringer og henter en ændret tabel til gennemgang. Ellers kan du selv hente den igen. **K-historik** viser også tabeller fra det tidligere login. Tabeller uden serienummer holdes for sig, da flere printere kan have samme navn. Der skrives ingen kalibreringsdata tilbage til printeren.

Bambu Studios [kode til kalibreringer](https://github.com/bambulab/BambuStudio/blob/v02.09.02.65/src/slic3r/GUI/DeviceManager.cpp#L2077-L2130) viser separate funktioner til bl.a. vibrationer, pladenivellering, motorstøj, dyser og automatisk Flow Dynamics. Sidstnævnte bruger konkrete dyse-, materiale- og temperaturvalg. Hvad der må startes lokalt, afhænger af model og firmware. Brug printeren eller Bambu Studio til at starte en kalibrering under opsyn. Fjord3D har kun læseadgang i denne del af guiden.

I den medfølgende Bambu Studio 2.9.2.65 angiver modelprofilerne `O1D.json` (H2D) og `N10.json` (H3C) følgende muligheder. [Studio læser disse egenskaber fra printerprofilen](https://github.com/bambulab/BambuStudio/blob/v02.09.02.65/src/slic3r/GUI/DeviceCore/DevConfig.cpp#L63-L73). De bekræfter ikke, at en bestemt firmware accepterer fjernstart.

| Kalibrering i Studio | H2D | H3C |
| --- | --- | --- |
| Automatisk Flow Dynamics | Ja | Ja |
| Flere dysediametre | Ja | Ja |
| Dyseforskydning | Ja | Ja |
| Højtemperaturkalibrering af plade | Ja | Nej |
| LiDAR-kalibrering | Nej | Nej |

## Når du er klar til et print

1. Vælg den rigtige plade og maskinprofil i sliceren. Slice og kontrollér lag, materialer og placering i **Vis lag**.
2. Vælg **Print på LAN** og den rigtige printer. Fjord3D kontrollerer filens rettigheder, kontrolsum, printermodel og tilgængelige oplysninger om dyser, plade og AMS. Mangler en entydig placering, skal du kontrollere den fysiske opsætning.
3. Kontrollér den monterede pladetype, tom plade, dyser, flow, farver, materiale og hver enkelt AMS-plads. Se efter, at hele printområdet er frit. En ekstern spole kræver ét materiale og en entydig dyse.
4. Bekræft begge felter og vælg først derefter **Send og start print**. Følg første test ved printeren. Hvis svaret går tabt, skal du kontrollere printerens display, før du gør mere. En allerede overført fil kan være blevet liggende på printeren. Fjord3D gensender ikke kommandoen.

## Netværk og opdatering

- Docker Compose starter automatisk `printer-discovery` sammen med Fjord3D. Opdatér som normalt med `sh "Useful Scripts/fjord3d-update.sh" --no-cleanup`. Kun søgetjenesten bruger Linux-værtens netværk. Den modtager Bambu SSDP på UDP 1990 og 2021 under søgningen og afleverer kun IP og serienummer via en lokal Unix-socket. Den har ingen adgang til Fjord3D-data eller LAN-koder. Webporten er uændret. Hvis du tidligere valgte `docker-compose.lan.yml` i `.env`, kan du fjerne det ekstra filnavn og bruge den normale Compose-fil igen.
- **Proxmox** · Værten for Docker er den VM eller LXC, hvor Docker kører. Dens netkort skal modtage multicast og broadcast fra printernes LAN. Tjek netværksbro, VLAN og firewall, hvis søgningen er tom. Hvis printerne står på et andet VLAN, kan manuel tilslutning via IP stadig virke. Åbn ingen porte mod internettet.
- **Test fra serveren** · Kør `docker compose ps printer-discovery` og derefter `docker compose exec -T fjord3d python3 -c "from printer_discovery import discover; print(len(discover()))"`. Vent otte sekunder. Tallet viser, hvor mange printere serveren hører, uden at udskrive serienumre. Hvis tjenesten mangler, så kør `docker compose up -d --build fjord3d`.
- Bevar eksisterende data, `/data/secret_key.txt`, database, uploadmapper og private profiler ved opdatering. LAN-koder krypteres med en nøgle afledt af serverens hemmelighed og kontoen. Beskyt også sikkerhedskopierne. Tidligere fælles H2D- og H3C-forbindelser kan kun overføres automatisk, når der er én entydig administratorkonto.
- Brug HTTPS til Fjord3D og bevar det oprindelige Host-felt gennem en eventuel proxy. Deaktivér buffering på `/api/slice/lan/camera`. Giv overførsler tid til at fuldføre. Undgå logning af anmodningstekster. Fjord3D accepterer også HTTP på localhost til lokale test.
- Tillad fra serveren til printeren kun de nødvendige lokale forbindelser. Status og styring bruger MQTT over TLS på TCP 8883, print bruger implicit FTPS på TCP 990 med passive dataforbindelser til samme IP, og kameraet bruger RTSPS på TCP 322. Hold printerportene lukkede mod internettet. Du skal ikke sætte videresendelse af porte op.
- Første opgradering fra den gamle grafiske Studio-tjeneste er beskrevet i [opdateringsvejledningen](../Useful%20Scripts/README.md). Serveren bruger fortsat Bambu Studio som slicermotor.

## Hvad der er verificeret

[H2D-manualen, afsnit 7.3](https://csm.bblcdn.com/hub/4668d0ca43994ff3bff4b37f1a65c2e7.pdf#page=99) beskriver LAN Only, Liveview og Developer Mode. [H3C-startvejledningen](https://csm.bblcdn.com/hub/a266e42b98094a63b46b434c0c382725.pdf) dokumenterer ikke alle netværksmenuer. Placeringen på H3C følger også [Bambu Bars modeloversigt](https://bambubar.app/guides/bambu-lab-access-code) og [vejledning om lokal styring](https://bambubar.app/guides/bambu-lab-developer-mode). Se også [lokalisering af serienummer](https://help.simplyprint.io/en/article/bambu-lab-webcam-not-working-guide-pw6z3q/).

Datamodellen bygger på Bambu Studios [kalibreringstabeller](https://github.com/bambulab/BambuStudio/blob/v02.09.02.65/src/slic3r/GUI/DeviceCore/DevCalib.cpp), [dyser](https://github.com/bambulab/BambuStudio/blob/v02.09.02.65/src/slic3r/GUI/DeviceCore/DevNozzleSystem.cpp) og [materialeføring](https://github.com/bambulab/BambuStudio/blob/v02.09.02.65/src/slic3r/GUI/DeviceCore/DevFilaSystem.cpp). Lokale protokoldetaljer er også sammenholdt med [Bambu Printer Manager](https://synman.github.io/bambu-printer-manager/mqtt-protocol-reference/), [H3C Hub](https://github.com/jangtrinh/design-os-h3c-hub) og [OpenBambuAPI om video](https://github.com/Doridian/OpenBambuAPI/blob/main/video.md). Det er fællesskabets erfaringer. De automatiske test bruger simulerede printere. Den enkelte printers firmware, kamerastrøm, fysiske materialeføring, K-tabel og godkendelse af kommandoer skal bekræftes lokalt.
