-- Migración: bandera `correos.procesado` para reintento seguro ante fallos tras persistir — 2026-12-15
-- Para correr A MANO en el SQL Editor de Supabase.
-- Es 100 % aditiva: agrega una columna booleana con default true (todos los correos ya existentes
-- quedan marcados como procesados). No toca ni borra datos existentes. Se puede correr dos veces.

begin;

-- correos: `false` mientras el grafo está procesando el correo; pasa a `true` al terminar sin error.
-- Si falla un nodo posterior a `persistir` (Notion, enriquecimiento, DB), el próximo ciclo vuelve
-- a intentar el correo en vez de descartarlo como "duplicado".
alter table tickets_allianz.correos
  add column if not exists procesado boolean not null default true;

create index if not exists ix_correos_origen_procesado
  on tickets_allianz.correos (origen) where procesado is true;

commit;

-- Verificación (tiene que devolver 2 filas con "ok")
select 'correos.procesado' as chequeo,
       case when exists (select 1 from information_schema.columns where table_schema = 'tickets_allianz'
                          and table_name = 'correos' and column_name = 'procesado') then 'ok' else 'FALTA' end as resultado
union all
select 'ix_correos_origen_procesado',
       case when to_regclass('tickets_allianz.ix_correos_origen_procesado') is not null then 'ok' else 'FALTA' end;

-- Vuelta atrás (solo si hace falta; sacar los "--" y correr)
-- begin;
-- drop index if exists tickets_allianz.ix_correos_origen_procesado;
-- alter table tickets_allianz.correos drop column if exists procesado;
-- commit;
