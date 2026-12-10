const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');

const VERSION = '7.0.0-rc.9';
const HUELLA = '8b9329ddf95fa7a1785826d8861af236f5f055ff22a5ed1ce52afdf9565d873e';
const MARCA = '// Demo: ack de los nodos status (Baileys #2866).';

function huella(texto) {
  return crypto.createHash('sha256').update(texto).digest('hex');
}

function localizar() {
  let dir = path.dirname(require.resolve('baileys'));
  for (let i = 0; i < 6; i++, dir = path.dirname(dir)) {
    const archivo = path.join(dir, 'package.json');
    if (!fs.existsSync(archivo)) continue;
    const paquete = JSON.parse(fs.readFileSync(archivo, 'utf8'));
    if (paquete.name === 'baileys' || paquete.name === '@whiskeysockets/baileys') {
      return { version: paquete.version, archivo: path.join(dir, 'lib/Socket/messages-recv.js') };
    }
  }
  throw new Error('No se encontró la instalación de Baileys.');
}

function procesoActual() {
  const stat = fs.readFileSync('/proc/1/stat', 'utf8');
  const inicio = stat.slice(stat.lastIndexOf(')') + 1).trim().split(/\s+/)[19];
  const arranque = fs.readFileSync('/proc/sys/kernel/random/boot_id', 'utf8').trim();
  if (!inicio || !arranque) throw new Error('No se pudo identificar el proceso del contenedor.');
  return arranque + '|' + inicio;
}

function corregirFuente(texto) {
  if (/\.on\(\s*(['"])CB:status\1/.test(texto)) return texto;
  const ancla = /^[ \t]*ws\.on\((['"])CB:notification\1,/gm;
  const coincidencias = [...texto.matchAll(ancla)];
  if (coincidencias.length !== 1 || !/\bconst\s+sendMessageAck\s*=/.test(texto) || !texto.includes('onUnexpectedError')) {
    throw new Error('La estructura del receptor difiere de la versión revisada.');
  }
  const posicion = coincidencias[0].index;
  const espacio = coincidencias[0][0].match(/^[ \t]*/)[0];
  const lineas = [MARCA, "ws.on('CB:status', (node) => {",
    "    sendMessageAck(node).catch(error => onUnexpectedError(error, 'acking status stanza'));", '});', ''];
  return texto.slice(0, posicion) + lineas.map(l => espacio + l).join('\n') + '\n' + texto.slice(posicion);
}

function escribirAtomico(archivo, datos) {
  const temporal = archivo + '.demo-' + crypto.randomBytes(6).toString('hex') + '.tmp.js';
  try {
    fs.writeFileSync(temporal, datos, { flag: 'wx', mode: 0o600 });
    fs.renameSync(temporal, archivo);
  } finally {
    fs.rmSync(temporal, { force: true });
  }
}

function reparar(aplicar) {
  const motor = localizar();
  const fuente = fs.readFileSync(motor.archivo, 'utf8');
  const actual = huella(fuente);
  const metadatos = motor.archivo + '.demo-status.json';
  if (fuente.includes(MARCA)) {
    const datos = JSON.parse(fs.readFileSync(metadatos, 'utf8'));
    if (datos.original !== HUELLA || datos.corregido !== actual) {
      throw new Error('La corrección existente requiere revisión de su integridad.');
    }
    return { estado: 'listo', version: motor.version, necesita_reinicio: datos.proceso === procesoActual() };
  }
  if (/\.on\(\s*(['"])CB:status\1/.test(fuente)) {
    return { estado: 'listo', version: motor.version, necesita_reinicio: false };
  }
  if (motor.version !== VERSION || actual !== HUELLA) {
    return { estado: 'no_aplicable', version: motor.version, necesita_reinicio: false };
  }
  if (!aplicar) return { estado: 'pendiente', version: motor.version, necesita_reinicio: false };

  const nueva = corregirFuente(fuente);
  const temporal = motor.archivo + '.demo-' + crypto.randomBytes(6).toString('hex') + '.tmp.js';
  const respaldo = motor.archivo + '.demo-original';
  try {
    fs.copyFileSync(motor.archivo, respaldo, fs.constants.COPYFILE_EXCL);
  } catch (error) {
    if (error.code !== 'EEXIST') throw error;
    if (huella(fs.readFileSync(respaldo, 'utf8')) !== HUELLA) {
      throw new Error('La copia original requiere revisión de su integridad.');
    }
  }
  try {
    const atributos = fs.statSync(motor.archivo);
    fs.writeFileSync(temporal, nueva, { flag: 'wx', mode: atributos.mode & 0o777 });
    fs.chownSync(temporal, atributos.uid, atributos.gid);
    const validacion = spawnSync(process.execPath, ['--check', temporal], { encoding: 'utf8', timeout: 10000 });
    if (validacion.status !== 0) throw new Error('La comprobación de sintaxis del receptor falló.');
    escribirAtomico(metadatos, JSON.stringify({ original: HUELLA, corregido: huella(nueva), proceso: procesoActual() }));
    fs.renameSync(temporal, motor.archivo);
  } finally {
    fs.rmSync(temporal, { force: true });
  }
  return { estado: 'aplicado', version: motor.version, necesita_reinicio: true };
}

function main() {
  try {
    process.stdout.write(JSON.stringify(reparar(process.argv.includes('--aplicar'))));
  } catch (error) {
    process.stdout.write(JSON.stringify({ estado: 'error', detalle: error.message }));
    process.exitCode = 1;
  }
}

module.exports = { corregirFuente, reparar };
if (require.main === module || process.argv[1] === '-') main();
